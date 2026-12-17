"""Wikimedia Commons discovery over its official MediaWiki Action API."""
from __future__ import annotations

import csv
import hashlib
import html
import json
import logging
import os
import re
import tempfile
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable
from html.parser import HTMLParser

from .http_utils import download_url, request_json
from .rights import RightsError, authorize_video, authorize_video_file

API_URL = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "AI-Clip-Factory/0.1 (local rights-aware media discovery)"
CATEGORIES = {
    "funny": ("funny moment", "comedy scene"),
    "animals": ("animals", "wildlife"),
    "entertainment": ("entertainment", "performance"),
    "science": ("science experiment", "science demonstration"),
    "technology": ("technology", "robotics"),
    "sports": ("sports", "athletics"),
    "education": ("educational", "teaching"),
    "unusual_events": ("unusual event", "rare phenomenon"),
    "storytelling": ("storytelling", "oral history"),
}
RIGHTS_FIELDS = [
    "source_name", "platform", "channel_url", "permission_type",
    "permission_evidence", "allowed_use", "attribution_required", "approved",
    "notes", "expires_on",
]
QUEUE_FIELDS = ["video_path", "source_name"]
LICENSE_RE = re.compile(
    r"^(?:CC BY(?:-SA)? (?:2\.0|2\.5|3\.0|4\.0)|CC0 1\.0|Public domain(?: mark)?|PD-old(?:-100)?|PD-US)$",
    re.IGNORECASE,
)


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return " ".join(part.strip() for part in self.parts if part.strip())


def _plain(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("value", "")
    parser = _TextExtractor()
    parser.feed(html.unescape(str(value or "")))
    return re.sub(r"\s+", " ", parser.text()).strip()


@dataclass(frozen=True)
class DiscoveryCandidate:
    page_id: int
    title: str
    source_url: str
    download_url: str
    creator: str
    license_name: str
    license_url: str
    attribution_required: bool
    attribution: str
    mime: str
    width: int
    height: int
    description: str
    categories: tuple[str, ...]
    score: float

    @property
    def source_name(self) -> str:
        return f"Wikimedia Commons:{self.page_id}"


def _license_allowed(name: str, license_url: str) -> bool:
    if not LICENSE_RE.fullmatch(name.strip()):
        return False
    parsed = urllib.parse.urlparse(license_url)
    normalized = name.strip().upper()
    if normalized.startswith("CC BY-SA "):
        expected_path = "/licenses/by-sa/" + normalized.removeprefix("CC BY-SA ")
    elif normalized.startswith("CC BY "):
        expected_path = "/licenses/by/" + normalized.removeprefix("CC BY ")
    elif normalized == "CC0 1.0":
        expected_path = "/publicdomain/zero/1.0"
    elif normalized.startswith(("PUBLIC DOMAIN", "PD-")):
        return parsed.scheme == "https" and parsed.hostname in {
            "commons.wikimedia.org", "creativecommons.org",
        } and ("publicdomain" in parsed.path or "wiki" in parsed.path)
    else:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == "creativecommons.org"
        and parsed.path.rstrip("/").endswith(expected_path)
    )


def _parse_candidate(page: dict, category: str) -> tuple[DiscoveryCandidate | None, str | None]:
    info = (page.get("imageinfo") or [{}])[0]
    metadata = info.get("extmetadata") or {}
    mime = str(info.get("mime", "")).lower()
    if not mime.startswith("video/"):
        return None, "not_video"
    title = str(page.get("title", ""))
    page_id = int(page.get("pageid", 0))
    download = str(info.get("url", ""))
    source_url = str(info.get("descriptionurl", ""))
    license_name = _plain(metadata.get("LicenseShortName"))
    license_url = _plain(metadata.get("LicenseUrl"))
    creator = _plain(metadata.get("Artist"))
    credit = _plain(metadata.get("Credit"))
    attribution = _plain(metadata.get("Attribution")) or credit or creator
    usage = _plain(metadata.get("UsageTerms"))
    permission = _plain(metadata.get("Permission"))
    if not _license_allowed(license_name, license_url):
        return None, "unverified_or_restricted_license"
    if not page_id or not source_url or not download or not license_url:
        return None, "missing_source_or_license_metadata"
    if urllib.parse.urlparse(source_url).hostname != "commons.wikimedia.org":
        return None, "untrusted_source_url"
    if urllib.parse.urlparse(download).hostname != "upload.wikimedia.org":
        return None, "untrusted_download_url"
    cc_by = license_name.upper().startswith("CC BY")
    attribution_required = cc_by
    raw_required = _plain(metadata.get("AttributionRequired")).casefold()
    if raw_required in {"true", "yes", "1"}:
        attribution_required = True
    if raw_required in {"false", "no", "0"} and cc_by:
        attribution_required = True
    if attribution_required and not attribution:
        return None, "missing_required_attribution"
    if not usage and not permission and not license_name.lower().startswith(("public domain", "pd-", "cc0")):
        return None, "missing_reuse_terms"
    description = _plain(metadata.get("ImageDescription"))
    width, height = int(info.get("width", 0) or 0), int(info.get("height", 0) or 0)
    if width < 240 or height < 240:
        return None, "insufficient_video_dimensions"
    terms = f"{title} {description}".casefold()
    category_match = 1.0 if any(word in terms for word in category.replace("_", " ").split()) else 0.0
    resolution_score = min((width * height) / (1920 * 1080), 1.0)
    description_score = min(len(description.split()) / 40, 1.0)
    score = round(category_match * 2 + resolution_score + description_score, 3)
    return DiscoveryCandidate(
        page_id, title, source_url, download, creator, license_name, license_url,
        attribution_required, attribution, mime, width, height, description,
        (category,), score,
    ), None


def fetch_json(url: str, timeout: float = 30, retries: int = 3) -> dict:
    return request_json(url, timeout=timeout, retries=retries)


def _search_url(query: str, limit: int) -> str:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{query} filetype:video",
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|sha1|user|extmetadata",
        "iiextmetadatalanguage": "en",
        "format": "json",
        "formatversion": "2",
    }
    return API_URL + "?" + urllib.parse.urlencode(params)


def discover_candidates(*, categories: dict[str, tuple[str, ...]] | None = None,
                        per_query: int = 10, request_timeout: float = 30, retries: int = 3,
                        requester: Callable[[str], dict] = fetch_json,
                        logger: logging.Logger | None = None) -> tuple[list[DiscoveryCandidate], list[dict], int]:
    candidates: dict[int, DiscoveryCandidate] = {}
    rejected: list[dict] = []
    discovered = 0
    for category, queries in (categories or CATEGORIES).items():
        for query in queries:
            if logger:
                logger.info(json.dumps({"event": "commons_search_started",
                                        "category": category, "query": query}))
            try:
                url = _search_url(query, per_query)
                payload = (requester(url, timeout=request_timeout, retries=retries)
                           if requester is fetch_json else requester(url))
            except Exception as exc:
                rejected.append({"query": query, "reason": "search_error", "detail": str(exc)})
                if logger:
                    logger.error(json.dumps({"event": "commons_search_error",
                                             "query": query, "error": str(exc)}))
                continue
            pages = (payload.get("query") or {}).get("pages") or []
            if isinstance(pages, dict):
                pages = list(pages.values())
            for page in pages:
                discovered += 1
                candidate, reason = _parse_candidate(page, category)
                if reason:
                    rejected.append({"title": page.get("title", ""), "reason": reason})
                    continue
                existing = candidates.get(candidate.page_id)
                if existing is None or candidate.score > existing.score:
                    candidates[candidate.page_id] = candidate
                elif category not in existing.categories:
                    candidates[candidate.page_id] = DiscoveryCandidate(
                        **{**asdict(existing), "categories": existing.categories + (category,)}
                    )
    ranked = sorted(candidates.values(), key=lambda item: (-item.score, item.page_id))
    return ranked, rejected, discovered


def _read_csv(path: Path, fields: list[str]) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not set(fields).issubset(reader.fieldnames):
            raise ValueError(f"{path} is missing required columns: {fields}")
        return [{field: row.get(field, "") or "" for field in fields} for row in reader]


def _write_csv_atomic(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False,
                                     dir=path.parent, suffix=".tmp") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def _download(url: str, destination: Path, *, downloader: Callable = None,
              max_bytes: int = 2_000_000_000) -> None:
    if downloader is not None:
        downloader(url, destination)
    else:
        download_url(url, destination, allowed_hosts={"upload.wikimedia.org"},
                     timeout=300, retries=3, maximum=max_bytes)
    if not destination.is_file() or destination.stat().st_size < 1024:
        destination.unlink(missing_ok=True)
        raise ValueError("Downloaded file is missing or unexpectedly small.")


def discover_and_queue(*, rights_csv: str | Path, manifest_csv: str | Path,
                       download_dir: str | Path, report_path: str | Path,
                       dry_run: bool = False, per_query: int = 10,
                       request_timeout: float = 30, retries: int = 3,
                       categories: dict[str, tuple[str, ...]] | None = None,
                       requester: Callable[[str], dict] = fetch_json,
                       downloader: Callable | None = None,
                       logger: logging.Logger | None = None) -> dict:
    rights_path, manifest_path, downloads = Path(rights_csv), Path(manifest_csv), Path(download_dir)
    eligible, rejected, discovered = discover_candidates(
        categories=categories, per_query=per_query, request_timeout=request_timeout,
        retries=retries, requester=requester, logger=logger
    )
    rights_rows = _read_csv(rights_path, RIGHTS_FIELDS)
    queue_rows = _read_csv(manifest_path, QUEUE_FIELDS)
    registered = {row["source_name"].casefold(): row for row in rights_rows}
    queued_sources = {row["source_name"].casefold() for row in queue_rows}
    known_paths = {str(Path(row["video_path"]).resolve()).casefold()
                   for row in queue_rows if row["video_path"]}
    report = {
        "source": "Wikimedia Commons", "dry_run": dry_run,
        "discovered": discovered, "candidates": len(eligible),
        "eligible": 0, "rejected": len(rejected), "queued": 0,
        "rejections": [row for row in rejected if row.get("reason") != "search_error"],
        "items": [], "errors": [row for row in rejected if row.get("reason") == "search_error"],
    }
    report["rejected"] = len(report["rejections"])
    for candidate in eligible:
        output = {
            "title": candidate.title, "source_name": candidate.source_name,
            "source_url": candidate.source_url, "creator": candidate.creator,
            "license": candidate.license_name, "license_url": candidate.license_url,
            "attribution_required": candidate.attribution_required,
            "attribution": candidate.attribution, "score": candidate.score,
            "categories": list(candidate.categories),
            "rights_gate": "manual approval required",
        }
        report["items"].append(output)
        row = registered.get(candidate.source_name.casefold())
        try:
            if row is None:
                raise RightsError("Add and manually approve this item in the rights register first.")
            authorize_video(candidate.source_name, rights_path)
            if row["platform"].casefold() != "wikimedia commons":
                raise RightsError("Rights register platform does not match Wikimedia Commons.")
            if row["channel_url"].rstrip("/") != candidate.source_url.rstrip("/"):
                raise RightsError("Rights register source URL does not match this file.")
            if row["permission_type"].strip().casefold() != candidate.license_name.casefold():
                raise RightsError("Rights register license does not match Commons metadata.")
            if row["permission_evidence"].strip().rstrip("/") != candidate.license_url.strip().rstrip("/"):
                raise RightsError("Rights evidence URL does not match Commons metadata.")
        except RightsError as exc:
            report["rejected"] += 1
            report["rejections"].append({
                "title": candidate.title, "reason": "rights_not_approved", "detail": str(exc),
            })
            output["rights_gate"] = str(exc)
            continue
        extension = Path(urllib.parse.urlparse(candidate.download_url).path).suffix.lower()
        if extension not in {".webm", ".ogv", ".ogg", ".mp4", ".mkv", ".mov"}:
            report["rejected"] += 1
            report["rejections"].append({"title": candidate.title, "reason": "unsupported_video_extension"})
            output["rights_gate"] = "approved; unsupported file extension"
            continue
        digest = hashlib.sha256(str(candidate.page_id).encode()).hexdigest()[:12]
        local_path = (downloads / f"commons-{candidate.page_id}-{digest}{extension}").resolve()
        if candidate.source_name.casefold() in queued_sources or str(local_path).casefold() in known_paths:
            report["rejected"] += 1
            report["rejections"].append({"title": candidate.title, "reason": "already_queued"})
            output["rights_gate"] = "manually approved; already queued"
            continue
        report["eligible"] += 1
        output["rights_gate"] = "manually approved"
        if dry_run:
            continue
        temporary = local_path.with_suffix(local_path.suffix + ".part")
        try:
            authorize_video(candidate.source_name, rights_path)
            _download(candidate.download_url, temporary, downloader=downloader)
            authorize_video_file(temporary, candidate.source_name, rights_path)
            os.replace(temporary, local_path)
            authorize_video_file(local_path, candidate.source_name, rights_path)
            queue_rows.append({"video_path": str(local_path), "source_name": candidate.source_name})
            _write_csv_atomic(manifest_path, QUEUE_FIELDS, queue_rows)
            queued_sources.add(candidate.source_name.casefold())
            known_paths.add(str(local_path).casefold())
            report["queued"] += 1
            if logger:
                logger.info(json.dumps({"event": "queued", "page_id": candidate.page_id,
                                        "license": candidate.license_name, "score": candidate.score}))
        except Exception as exc:
            report["errors"].append({"source": candidate.source_name, "error": str(exc)})
            if logger:
                logger.error(json.dumps({"event": "queue_error", "source": candidate.source_name,
                                         "error": str(exc)}))
            temporary.unlink(missing_ok=True)
    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
