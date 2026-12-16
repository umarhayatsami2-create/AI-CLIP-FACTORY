"""Rights-gated discovery from Internet Archive's official APIs."""
from __future__ import annotations

import csv
import hashlib
import http.client
import json
import logging
import os
import random
import socket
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


def _response_socket(response: object):
    pending = [response]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if callable(getattr(current, "settimeout", None)) and callable(getattr(current, "recv", None)):
            return current
        for attribute in ("fp", "raw", "_sock", "sock"):
            child = getattr(current, attribute, None)
            if child is not None:
                pending.append(child)
    return None


def _response_reader(response: object):
    candidates = [response, getattr(response, "fp", None)]
    for candidate in candidates:
        read1 = getattr(candidate, "read1", None)
        if callable(read1):
            return read1
    read = getattr(response, "read", None)
    if callable(read):
        return lambda size: read(1)
    raise ArchiveAPIError("Internet Archive returned an unreadable response body.")


def _read_response_body(response: object, *, deadline: float,
                        monotonic: Callable[[], float], max_bytes: int = 32 * 1024 * 1024) -> bytes:
    connection_socket = _response_socket(response)
    if connection_socket is None:
        raise ArchiveAPIError("Cannot enforce a response-body timeout for this connection.")
    reader = _response_reader(response)
    body = bytearray()
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Internet Archive response body exceeded the total request timeout.")
        connection_socket.settimeout(remaining)
        chunk = reader(64 * 1024)
        if monotonic() > deadline:
            raise TimeoutError("Internet Archive response body exceeded the total request timeout.")
        if not chunk:
            return bytes(body)
        body.extend(chunk)
        if len(body) > max_bytes:
            raise ArchiveAPIError(f"Internet Archive API response exceeded {max_bytes} bytes.")


def _request_json(url: str, *, timeout: float = 20, retries: int = 3,
                  opener: Callable = urllib.request.urlopen,
                  sleep: Callable[[float], None] = time.sleep,
                  random_value: Callable[[], float] = random.random,
                  monotonic: Callable[[], float] = time.monotonic) -> dict:
    if timeout <= 0:
        raise ValueError("Request timeout must be positive.")
    if not 1 <= retries <= 5:
        raise ValueError("Retries must be between 1 and 5.")
    last_error: Exception | None = None
    for attempt in range(retries):
        deadline = monotonic() + timeout
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with opener(request, timeout=timeout) as response:
                body = _read_response_body(response, deadline=deadline, monotonic=monotonic)
            return json.loads(body.decode("utf-8"))
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, socket.timeout, OSError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt + 1 < retries:
                sleep(min(8.0, (0.5 * (2 ** attempt)) + random_value() * 0.25))
    raise ArchiveAPIError(
        f"Internet Archive request to {url} failed after {retries} attempts "
        f"(timeout {timeout:g}s): {last_error}"
    ) from last_error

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


def _lucene_phrase(value: str) -> str:
    escaped = value.strip().replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _advanced_search_url(query: str, rows: int) -> str:
    allowed_licenses = " OR ".join(
        f"licenseurl:http*creativecommons.org{path}*"
        for path in LICENSE_PATHS
    )
    phrase = _lucene_phrase(query)
    content_terms = " OR ".join(
        f"{field}:{phrase}" for field in ("title", "subject", "description")
    )
    search_query = f"mediatype:movies AND ({allowed_licenses}) AND ({content_terms})"
    params = [
        ("q", search_query),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("fl[]", "description"),
        ("fl[]", "subject"),
        ("fl[]", "licenseurl"),
        ("fl[]", "date"),
        ("rows", str(rows)),
        ("page", "1"),
        ("output", "json"),
    ]
    return ADVANCED_SEARCH_URL + "?" + urllib.parse.urlencode(params)


def _search_doc_matches(doc: dict, query: str) -> bool:
    phrase = query.strip().casefold()
    if not phrase:
        return False
    return any(
        phrase in _field(doc.get(field)).casefold()
        for field in ("title", "subject", "description")
    )


def _metadata_url(identifier: str) -> str:
    return METADATA_URL + urllib.parse.quote(identifier, safe="") + "?output=json"


def _candidate_from_metadata(identifier: str, metadata: dict, category: str) -> tuple[ArchiveCandidate | None, str | None]:
    item = metadata.get("metadata") or {}
    if str(item.get("mediatype", "")).casefold() != "movies":
        return None, "not_movie_item"
    if any(str(item.get(key, "")).casefold() not in {"", "false", "0", "no"}
           for key in ("access-restricted-item", "access-restricted")):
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
        if str(file_data.get("access-restricted", "")).casefold() not in {"", "false", "0", "no"}:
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
                        timeout: float = 300, retries: int = 3,
                        opener: Callable = urllib.request.urlopen,
                        sleep: Callable[[float], None] = time.sleep,
                        monotonic: Callable[[], float] = time.monotonic) -> None:
    if timeout <= 0 or not 1 <= retries <= 5:
        raise ValueError("Download timeout must be positive and retries must be between 1 and 5.")
    request = urllib.request.Request(candidate.download_url, headers={"User-Agent": USER_AGENT})
    target.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for attempt in range(retries):
        deadline = monotonic() + timeout
        try:
            target.unlink(missing_ok=True)
            with opener(request, timeout=timeout) as response, target.open("wb") as output:
                connection_socket = _response_socket(response)
                if connection_socket is None:
                    raise ArchiveAPIError("Cannot enforce a media-download body timeout.")
                reader = _response_reader(response)
                total = 0
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Internet Archive media download exceeded its deadline.")
                    connection_socket.settimeout(remaining)
                    block = reader(64 * 1024)
                    if monotonic() > deadline:
                        raise TimeoutError("Internet Archive media download exceeded its deadline.")
                    if not block:
                        break
                    total += len(block)
                    if total > candidate.file_size:
                        raise ValueError("Downloaded file exceeds the API-reported size.")
                    output.write(block)
            if not target.is_file() or target.stat().st_size != candidate.file_size:
                raise ValueError("Downloaded file size does not match Internet Archive metadata.")
            return
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, socket.timeout, OSError, ValueError) as exc:
            last_error = exc
            target.unlink(missing_ok=True)
            if attempt + 1 < retries:
                sleep(min(8.0, 0.5 * (2 ** attempt)))
    raise ArchiveAPIError(
        f"Internet Archive file download failed after {retries} attempts "
        f"(timeout {timeout:g}s): {last_error}"
    ) from last_error

def discover_and_queue(*, rights_csv: str | Path, manifest_csv: str | Path,
                       download_dir: str | Path, report_path: str | Path,
                       dry_run: bool = False, per_query: int = 5,
                       request_timeout: float = 20, download_timeout: float = 300,
                       retries: int = 3,
                       categories: dict[str, tuple[str, ...]] | None = None,
                       requester: Callable[..., dict] = _request_json,
                       downloader: Callable[..., None] = _download_official,
                       logger: logging.Logger | None = None) -> dict:
    rights_path, queue_path = Path(rights_csv), Path(manifest_csv)
    downloads = Path(download_dir)
    category_queries = categories or CATEGORIES
    candidates: dict[str, ArchiveCandidate] = {}
    rejected: list[dict] = []
    discovered = 0
    errors: list[dict] = []
    seen_identifiers: set[str] = set()
    for category, queries in category_queries.items():
        for query in queries:
            try:
                if logger:
                    logger.info(json.dumps({"event": "search_started", "category": category,
                                            "query": query}))
                payload = requester(_advanced_search_url(query, per_query),
                                    timeout=request_timeout, retries=retries)
                docs = ((payload.get("response") or {}).get("docs") or [])
                discovered += len(docs)
                for doc in docs:
                    identifier = _field(doc.get("identifier"))
                    if not identifier:
                        rejected.append({"identifier": "", "reason": "missing_identifier"})
                        continue
                    if not _search_doc_matches(doc, query):
                        rejected.append({"identifier": identifier,
                                         "reason": "irrelevant_search_result", "query": query})
                        continue
                    if identifier in seen_identifiers:
                        continue
                    seen_identifiers.add(identifier)
                    try:
                        if logger:
                            logger.info(json.dumps({"event": "metadata_started",
                                                    "identifier": identifier, "category": category}))
                        details = requester(_metadata_url(identifier),
                                            timeout=request_timeout, retries=retries)
                        candidate, reason = _candidate_from_metadata(identifier, details, category)
                    except ArchiveAPIError as exc:
                        errors.append({"identifier": identifier, "error": str(exc)})
                        if logger:
                            logger.error(json.dumps({"event": "metadata_error",
                                                     "identifier": identifier, "error": str(exc)}))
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
    rights_rows = _load_rows(rights_path, RIGHTS_FIELDS)
    queue_rows = _load_rows(queue_path, QUEUE_FIELDS)
    registered = {row["source_name"]: row for row in rights_rows}
    queued_sources = {row["source_name"].casefold() for row in queue_rows}
    queued_paths = {str(Path(row["video_path"]).resolve()).casefold()
                    for row in queue_rows if row["video_path"]}
    report = {
        "source": "Internet Archive",
        "dry_run": dry_run,
        "discovered": discovered,
        "eligible": 0,
        "rejected": len(rejected),
        "queued": 0,
        "rejections": rejected,
        "errors": errors,
        "items": [],
    }
    queueable: list[tuple[ArchiveCandidate, Path]] = []
    for candidate in ranked:
        output_item = {
            "identifier": candidate.identifier, "title": candidate.title,
            "creator": candidate.creator, "description": candidate.description,
            "mediatype": "movies", "source_url": candidate.source_url,
            "license_url": candidate.license_url, "license": candidate.license_name,
            "attribution_required": candidate.attribution_required,
            "file_name": candidate.file_name, "file_format": candidate.file_format,
            "file_size": candidate.file_size, "score": candidate.score,
            "rights_gate": "not authorized",
        }
        row = registered.get(candidate.source_name)
        try:
            if not row:
                raise RightsError("Manual approval is required in the rights register.")
            authorize_video(candidate.source_name, rights_path)
            if row["platform"].casefold() != "internet archive":
                raise RightsError("Rights register platform does not match Internet Archive.")
            if row["channel_url"].rstrip("/") != candidate.source_url.rstrip("/"):
                raise RightsError("Rights register source URL does not match this item.")
            if row["permission_type"].strip().casefold() != candidate.license_name.casefold():
                raise RightsError("Rights register license does not match current item metadata.")
            if row["permission_evidence"].strip().rstrip("/") != candidate.license_url.strip().rstrip("/"):
                raise RightsError("Rights evidence URL does not match the item license metadata.")
        except RightsError as exc:
            report["rejected"] += 1
            report["rejections"].append({"identifier": candidate.identifier,
                                         "reason": "rights_not_approved", "detail": str(exc)})
            output_item["rights_gate"] = str(exc)
            report["items"].append(output_item)
            continue
        extension = Path(candidate.file_name).suffix.lower()
        filename = f"ia-{hashlib.sha256(candidate.identifier.encode()).hexdigest()[:16]}{extension}"
        local_path = (downloads / filename).resolve()
        if candidate.source_name.casefold() in queued_sources or str(local_path).casefold() in queued_paths:
            report["rejected"] += 1
            report["rejections"].append({"identifier": candidate.identifier, "reason": "already_queued"})
            output_item["rights_gate"] = "approved; already queued"
            report["items"].append(output_item)
            continue
        report["eligible"] += 1
        output_item["rights_gate"] = "manually approved"
        if not dry_run:
            queueable.append((candidate, local_path))
        report["items"].append(output_item)
    if not dry_run:
        for candidate, local_path in queueable:
            temporary = local_path.with_suffix(local_path.suffix + ".part")
            try:
                authorize_video(candidate.source_name, rights_path)
                downloader(candidate, temporary, timeout=download_timeout, retries=retries)
                authorize_video_file(temporary, candidate.source_name, rights_path)
                os.replace(temporary, local_path)
                authorize_video_file(local_path, candidate.source_name, rights_path)
                queue_rows.append({"video_path": str(local_path), "source_name": candidate.source_name})
                _save_rows(queue_path, QUEUE_FIELDS, queue_rows)
                queued_sources.add(candidate.source_name.casefold())
                queued_paths.add(str(local_path).casefold())
                report["queued"] += 1
                if logger:
                    logger.info(json.dumps({"event": "queued", "identifier": candidate.identifier,
                                            "license": candidate.license_name}))
            except (OSError, ValueError, ArchiveAPIError, RightsError) as exc:
                report["errors"].append({"identifier": candidate.identifier, "error": str(exc)})
                temporary.unlink(missing_ok=True)
                if logger:
                    logger.error(json.dumps({"event": "item_error", "identifier": candidate.identifier,
                                             "error": str(exc)}))
    report_file = Path(report_path)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
