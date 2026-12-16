"""Rights-gated discovery from Internet Archive's official APIs."""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import random
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .rights import RightsError, authorize_video, authorize_video_file, load_approved_sources

ADVANCED_SEARCH_URL = "https://archive.org/advancedsearch.php"
METADATA_URL = "https://archive.org/metadata/"
DOWNLOAD_URL = "https://archive.org/download/"
USER_AGENT = "AI-Clip-Factory/0.1 (rights-gated local discovery)"
CATEGORIES = {
    "funny": ("funny", "comedy"),
    "animals": ("animals", "wildlife"),
    "entertainment": ("entertainment", "performance"),
    "science": ("science", "experiment"),
    "technology": ("technology", "robotics"),
    "sports": ("sports", "athletics"),
    "education": ("education", "tutorial"),
    "unusual_events": ("unusual event", "rare phenomenon"),
    "storytelling": ("storytelling", "oral history"),
}
RIGHTS_FIELDS = [
    "source_name", "platform", "channel_url", "permission_type",
    "permission_evidence", "allowed_use", "attribution_required", "approved",
    "notes", "expires_on",
]
QUEUE_FIELDS = ["video_path", "source_name"]
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".webm", ".ogv", ".ogg", ".mkv", ".mov", ".avi"}
LICENSE_PATHS = {
    "/licenses/by/2.0": "CC BY 2.0",
    "/licenses/by/2.5": "CC BY 2.5",
    "/licenses/by/3.0": "CC BY 3.0",
    "/licenses/by/4.0": "CC BY 4.0",
    "/licenses/by-sa/2.0": "CC BY-SA 2.0",
    "/licenses/by-sa/2.5": "CC BY-SA 2.5",
    "/licenses/by-sa/3.0": "CC BY-SA 3.0",
    "/licenses/by-sa/4.0": "CC BY-SA 4.0",
    "/publicdomain/zero/1.0": "CC0 1.0",
    "/publicdomain/mark/1.0": "Public Domain Mark 1.0",
}


class ArchiveAPIError(RuntimeError):
    """Raised when an official Internet Archive endpoint cannot be read."""


@dataclass(frozen=True)
class ArchiveCandidate:
    identifier: str
    title: str
    creator: str
    description: str
    source_url: str
    license_url: str
    license_name: str
    attribution_required: bool
    file_name: str
    file_format: str
    file_size: int
    score: float

    @property
    def source_name(self) -> str:
        return f"Internet Archive:{self.identifier}"

    @property
    def download_url(self) -> str:
        return DOWNLOAD_URL + urllib.parse.quote(self.identifier, safe="") + "/" + urllib.parse.quote(self.file_name, safe="/")


def _request_json(url: str, *, timeout: float = 20, retries: int = 3,
                  opener: Callable = urllib.request.urlopen,
                  sleep: Callable[[float], None] = time.sleep,
                  random_value: Callable[[], float] = random.random) -> dict:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with opener(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt + 1 < retries:
                sleep(min(8.0, (0.5 * (2 ** attempt)) + random_value() * 0.25))
    raise ArchiveAPIError(f"Internet Archive request failed after {retries} attempts: {last_error}") from last_error


def _license_from_url(value: str) -> tuple[str, bool] | None:
    try:
        parsed = urllib.parse.urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or parsed.hostname != "creativecommons.org":
        return None
    path = parsed.path.rstrip("/").casefold()
    name = LICENSE_PATHS.get(path)
    if not name:
        return None
    requires_attribution = name.startswith(("CC BY", "CC BY-SA"))
    return name, requires_attribution


def _field(value: object) -> str:
    if isinstance(value, list):
        return "; ".join(str(part) for part in value if part)
    if value is None:
        return ""
    return str(value).strip()


def _category_score(category: str, title: str, description: str, creator: str) -> float:
    terms = set((title + " " + description).casefold().replace("-", " ").split())
    category_words = set(category.replace("_", " ").split())
    category_hits = len(terms & category_words)
    richness = min(len(description.split()) / 60, 1.0)
    creator_signal = 0.25 if creator else 0.0
    return round(category_hits * 2 + richness + creator_signal, 3)


def _advanced_search_url(query: str, rows: int) -> str:
    params = [
        ("q", f'mediatype:movies AND "{query}"'),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("fl[]", "description"),
        ("fl[]", "licenseurl"),
        ("fl[]", "date"),
        ("rows", str(rows)),
        ("page", "1"),
        ("output", "json"),
    ]
    return ADVANCED_SEARCH_URL + "?" + urllib.parse.urlencode(params)


def _metadata_url(identifier: str) -> str:
    return METADATA_URL + urllib.parse.quote(identifier, safe="") + "?output=json"


def _candidate_from_metadata(identifier: str, metadata: dict, category: str) -> tuple[ArchiveCandidate | None, str | None]:
    item = metadata.get("metadata") or {}
    if str(item.get("mediatype", "")).casefold() != "movies":
        return None, "not_movie_item"
    if any(key in item for key in ("access-restricted-item", "access-restricted")):
        return None, "access_restricted"
    license_value = _field(item.get("licenseurl"))
    license_data = _license_from_url(license_value)
    if not license_data:
        return None, "missing_or_incompatible_license"
    license_name, attribution_required = license_data
    creator = _field(item.get("creator"))
    if attribution_required and not creator:
        return None, "missing_required_creator_attribution"
    title = _field(item.get("title"))
    description = _field(item.get("description"))
    files = metadata.get("files") or []
    video_files = []
    for file_data in files:
        name = _field(file_data.get("name"))
        extension = Path(name).suffix.casefold()
        if extension not in VIDEO_EXTENSIONS:
            continue
        if str(file_data.get("private", "")).casefold() in {"true", "1", "yes"}:
            continue
        if "access-restricted" in file_data or "private" in file_data and file_data["private"]:
            continue
        try:
            size = int(file_data.get("size", 0) or 0)
        except (ValueError, TypeError):
            size = 0
        if size <= 1024:
            continue
        video_files.append((name, _field(file_data.get("format")), size))
    if not video_files:
        return None, "no_public_video_file"
    video_files.sort(key=lambda entry: (not entry[0].casefold().endswith(".mp4"), entry[0].casefold()))
    file_name, file_format, size = video_files[0]
    return ArchiveCandidate(
        identifier=identifier,
        title=title,
        creator=creator,
        description=description,
        source_url=f"https://archive.org/details/{urllib.parse.quote(identifier, safe='')}",
        license_url=license_value,
        license_name=license_name,
        attribution_required=attribution_required,
        file_name=file_name,
        file_format=file_format,
        file_size=size,
        score=_category_score(category, title, description, creator),
    ), None


def _load_rows(path: Path, fields: list[str]) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not set(fields).issubset(reader.fieldnames):
            raise ValueError(f"{path} is missing required columns: {fields}")
        return [{field: (row.get(field) or "") for field in fields} for row in reader]


def _save_rows(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False,
                                     dir=path.parent, suffix=".tmp") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _download_official(candidate: ArchiveCandidate, target: Path, *,
                        timeout: float = 60, opener: Callable = urllib.request.urlopen) -> None:
    request = urllib.request.Request(candidate.download_url, headers={"User-Agent": USER_AGENT})
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with opener(request, timeout=timeout) as response, target.open("wb") as output:
            total = 0
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > candidate.file_size:
                    raise ValueError("Downloaded file exceeds the API-reported size.")
                output.write(block)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if not target.is_file() or target.stat().st_size != candidate.file_size:
        target.unlink(missing_ok=True)
        raise ValueError("Downloaded file size does not match Internet Archive metadata.")


def discover_and_queue(*, rights_csv: str | Path, manifest_csv: str | Path,
                       download_dir: str | Path, report_path: str | Path,
                       dry_run: bool = False, per_query: int = 5,
                       categories: dict[str, tuple[str, ...]] | None = None,
                       requester: Callable[[str], dict] = _request_json,
                       downloader: Callable[[ArchiveCandidate, Path], None] = _download_official,
                       logger: logging.Logger | None = None) -> dict:
    rights_path, queue_path = Path(rights_csv), Path(manifest_csv)
    downloads = Path(download_dir)
    category_queries = categories or CATEGORIES
    candidates: dict[str, ArchiveCandidate] = {}
    rejected: list[dict] = []
    discovered = 0
    errors: list[dict] = []
    for category, queries in category_queries.items():
        for query in queries:
            try:
                payload = requester(_advanced_search_url(query, per_query))
                docs = ((payload.get("response") or {}).get("docs") or [])
                discovered += len(docs)
                for doc in docs:
                    identifier = _field(doc.get("identifier"))
                    if not identifier:
                        rejected.append({"identifier": "", "reason": "missing_identifier"})
                        continue
                    try:
                        details = requester(_metadata_url(identifier))
                        candidate, reason = _candidate_from_metadata(identifier, details, category)
                    except ArchiveAPIError as exc:
                        errors.append({"identifier": identifier, "error": str(exc)})
                        continue
                    if reason:
                        rejected.append({"identifier": identifier, "reason": reason})
                    elif candidate is not None:
                        previous = candidates.get(identifier)
                        if previous is None or candidate.score > previous.score:
                            candidates[identifier] = candidate
            except ArchiveAPIError as exc:
                errors.append({"query": query, "error": str(exc)})
                if logger:
                    logger.error(json.dumps({"event": "search_error", "query": query, "error": str(exc)}))
    ranked = sorted(candidates.values(), key=lambda item: (-item.score, item.identifier))
    report = {
        "source": "Internet Archive",
        "dry_run": dry_run,
        "discovered": discovered,
        "eligible": len(ranked),
        "rejected": len(rejected),
        "queued": 0,
        "rejections": rejected,
        "errors": errors,
        "items": [],
    }
    if dry_run:
        report["items"] = [{
            "identifier": c.identifier, "title": c.title, "creator": c.creator,
            "source_url": c.source_url, "license_url": c.license_url,
            "license": c.license_name, "attribution_required": c.attribution_required,
            "file_name": c.file_name, "file_format": c.file_format,
            "file_size": c.file_size, "score": c.score,
            "rights_gate": "requires matching manually approved rights-register entry",
        } for c in ranked]
    else:
        rights_rows = _load_rows(rights_path, RIGHTS_FIELDS)
        queue_rows = _load_rows(queue_path, QUEUE_FIELDS)
        registered = {row["source_name"]: row for row in rights_rows}
        queued_sources = {row["source_name"].casefold() for row in queue_rows}
        queued_paths = {str(Path(row["video_path"]).resolve()).casefold() for row in queue_rows if row["video_path"]}
        for candidate in ranked:
            try:
                row = registered.get(candidate.source_name)
                if not row:
                    raise RightsError("No manually approved rights-register entry for this Internet Archive item.")
                authorize_video(candidate.source_name, rights_path)
                if row["platform"].casefold() != "internet archive":
                    raise RightsError("Rights register platform does not match Internet Archive.")
                if row["channel_url"].rstrip("/") != candidate.source_url.rstrip("/"):
                    raise RightsError("Rights register source URL does not match this item.")
                if row["permission_type"].strip().casefold() != candidate.license_name.casefold():
                    raise RightsError("Rights register license does not match current item metadata.")
                if row["permission_evidence"].strip().rstrip("/") != candidate.license_url.strip().rstrip("/"):
                    raise RightsError("Rights evidence URL does not match the item license metadata.")
                if candidate.source_name.casefold() in queued_sources:
                    rejected.append({"identifier": candidate.identifier, "reason": "already_queued"})
                    report["rejected"] += 1
                    continue
                extension = Path(candidate.file_name).suffix.lower()
                filename = f"ia-{hashlib.sha256(candidate.identifier.encode()).hexdigest()[:16]}{extension}"
                local_path = (downloads / filename).resolve()
                if str(local_path).casefold() in queued_paths:
                    rejected.append({"identifier": candidate.identifier, "reason": "already_queued"})
                    report["rejected"] += 1
                    continue
                authorize_video(candidate.source_name, rights_path)
                temporary = local_path.with_suffix(local_path.suffix + ".part")
                downloader(candidate, temporary)
                authorize_video_file(local_path if local_path.exists() else temporary,
                                     candidate.source_name, rights_path)
                os.replace(temporary, local_path)
                authorize_video_file(local_path, candidate.source_name, rights_path)
                queue_rows.append({"video_path": str(local_path), "source_name": candidate.source_name})
                _save_rows(queue_path, QUEUE_FIELDS, queue_rows)
                queued_sources.add(candidate.source_name.casefold())
                queued_paths.add(str(local_path).casefold())
                report["queued"] += 1
                report["items"].append({"identifier": candidate.identifier, "title": candidate.title,
                                        "source_url": candidate.source_url, "file_name": candidate.file_name,
                                        "license": candidate.license_name, "queued_path": str(local_path)})
                if logger:
                    logger.info(json.dumps({"event": "queued", "identifier": candidate.identifier,
                                            "license": candidate.license_name}))
            except RightsError as exc:
                rejected.append({"identifier": candidate.identifier, "reason": "rights_not_approved",
                                 "detail": str(exc)})
                report["rejected"] += 1
            except (OSError, ValueError, ArchiveAPIError) as exc:
                errors.append({"identifier": candidate.identifier, "error": str(exc)})
                if logger:
                    logger.error(json.dumps({"event": "item_error", "identifier": candidate.identifier,
                                             "error": str(exc)}))
    report["rejections"] = rejected
    report["errors"] = errors
    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
