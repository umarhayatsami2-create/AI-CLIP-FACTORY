"""NASA Image and Video Library discovery with a human rights-approval gate."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .http_utils import HTTPClientError, download_url, request_json
from .internet_archive import QUEUE_FIELDS, RIGHTS_FIELDS, _load_rows, _save_rows
from .rights import RightsError, authorize_video, authorize_video_file

API_ROOT = "https://images-api.nasa.gov"
ASSET_HOST = "images-assets.nasa.gov"
NASA_POLICY_URL = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
CATEGORIES = {
    "funny": ("funny", "humorous"),
    "animals": ("animals", "wildlife"),
    "entertainment": ("entertainment", "performance"),
    "science": ("science", "experiment"),
    "technology": ("technology", "robotics"),
    "sports": ("sports", "athletics"),
    "education": ("education", "teaching"),
    "unusual_events": ("unusual event", "rare phenomenon"),
    "storytelling": ("storytelling", "mission history"),
}
RISK_TERMS = re.compile(r"(?:©|\bcopyright\b|all rights reserved|courtesy of|licensed music|third.party)", re.I)


@dataclass(frozen=True)
class NASACandidate:
    nasa_id: str
    title: str
    description: str
    creator: str
    center: str
    created: str
    keywords: tuple[str, ...]
    source_url: str
    asset_url: str
    attribution: str
    rights_flags: tuple[str, ...]
    category: str
    score: float

    @property
    def source_name(self) -> str:
        return f"NASA Image and Video Library:{self.nasa_id}"


def _text(value: object) -> str:
    if isinstance(value, list):
        return "; ".join(str(item).strip() for item in value if item)
    return str(value or "").strip()


def _search_url(query: str, rows: int) -> str:
    params = urllib.parse.urlencode({
        "q": query, "media_type": "video", "page": "1", "page_size": str(rows),
    })
    return f"{API_ROOT}/search?{params}"


def _asset_url(nasa_id: str) -> str:
    return f"{API_ROOT}/asset/{urllib.parse.quote(nasa_id, safe='')}"


def _media_asset_url(payload: dict) -> str | None:
    entries = (payload.get("collection") or {}).get("items") or []
    possible = []
    for entry in entries:
        href = str(entry.get("href", ""))
        parsed = urllib.parse.urlparse(href)
        if parsed.scheme != "https" or parsed.hostname != ASSET_HOST:
            continue
        suffix = Path(parsed.path).suffix.casefold()
        if suffix in {".mp4", ".mov", ".webm", ".m4v"}:
            possible.append(href)
    return sorted(possible, key=lambda value: (not value.casefold().endswith(".mp4"), value))[0] if possible else None


def discover_candidates(*, categories: dict[str, tuple[str, ...]] | None = None,
                        per_query: int = 10, timeout: float = 30, retries: int = 3,
                        requester: Callable[..., dict] = request_json,
                        logger: logging.Logger | None = None) -> tuple[list[NASACandidate], list[dict], int, list[dict]]:
    found: dict[str, NASACandidate] = {}
    rejected: list[dict] = []
    errors: list[dict] = []
    discovered = 0
    for category, queries in (categories or CATEGORIES).items():
        for query in queries:
            if logger:
                logger.info(json.dumps({"event": "nasa_search_started", "category": category, "query": query}))
            try:
                payload = requester(_search_url(query, per_query), timeout=timeout, retries=retries)
            except (HTTPClientError, OSError, ValueError) as exc:
                errors.append({"query": query, "error": str(exc)})
                if logger:
                    logger.error(json.dumps({"event": "nasa_search_error", "query": query, "error": str(exc)}))
                continue
            items = (payload.get("collection") or {}).get("items") or []
            discovered += len(items)
            for entry in items:
                data = (entry.get("data") or [{}])[0]
                nasa_id = _text(data.get("nasa_id"))
                title = _text(data.get("title"))
                description = _text(data.get("description"))
                keywords = tuple(str(word) for word in (data.get("keywords") or []))
                searchable = " ".join((title, description, " ".join(keywords))).casefold()
                if not nasa_id or query.casefold() not in searchable:
                    rejected.append({"nasa_id": nasa_id, "reason": "irrelevant_or_missing_id", "query": query})
                    continue
                if nasa_id in found:
                    continue
                if logger:
                    logger.info(json.dumps({"event": "nasa_asset_lookup", "nasa_id": nasa_id}))
                try:
                    asset_payload = requester(_asset_url(nasa_id), timeout=timeout, retries=retries)
                    asset_url = _media_asset_url(asset_payload)
                except (HTTPClientError, OSError, ValueError) as exc:
                    errors.append({"nasa_id": nasa_id, "error": str(exc)})
                    if logger:
                        logger.error(json.dumps({"event": "nasa_asset_error", "nasa_id": nasa_id, "error": str(exc)}))
                    continue
                if not asset_url:
                    rejected.append({"nasa_id": nasa_id, "reason": "no_official_video_asset"})
                    continue
                creator = _text(data.get("photographer"))
                secondary = _text(data.get("secondary_creator"))
                center = _text(data.get("center"))
                risk_text = " ".join((title, description, creator, secondary))
                flags = tuple(sorted(set(RISK_TERMS.findall(risk_text))))
                source_url = "https://images.nasa.gov/details/" + urllib.parse.quote(nasa_id, safe="")
                attribution = "NASA" + (f"; {creator}" if creator else "")
                score = round(sum(2 for word in category.replace("_", " ").split()
                                  if word.casefold() in searchable) + min(len(description.split()) / 60, 1), 3)
                found[nasa_id] = NASACandidate(
                    nasa_id, title, description, creator, center, _text(data.get("date_created")),
                    keywords, source_url, asset_url, attribution, flags, category, score,
                )
    return sorted(found.values(), key=lambda item: (-item.score, item.nasa_id)), rejected, discovered, errors


def discover_and_queue(*, rights_csv: str | Path, manifest_csv: str | Path,
                       download_dir: str | Path, report_path: str | Path,
                       dry_run: bool = False, per_query: int = 5,
                       timeout: float = 30, download_timeout: float = 300, retries: int = 3,
                       categories: dict[str, tuple[str, ...]] | None = None,
                       requester: Callable[..., dict] = request_json,
                       downloader: Callable[..., None] | None = None,
                       logger: logging.Logger | None = None) -> dict:
    rights_path, queue_path, downloads = Path(rights_csv), Path(manifest_csv), Path(download_dir)
    candidates, rejected, discovered, errors = discover_candidates(
        categories=categories, per_query=per_query, timeout=timeout, retries=retries,
        requester=requester, logger=logger,
    )
    rights_rows = _load_rows(rights_path, RIGHTS_FIELDS)
    queue_rows = _load_rows(queue_path, QUEUE_FIELDS)
    registered = {row["source_name"].casefold(): row for row in rights_rows}
    queued_sources = {row["source_name"].casefold() for row in queue_rows}
    queued_paths = {str(Path(row["video_path"]).resolve()).casefold() for row in queue_rows if row["video_path"]}
    report = {"source": "NASA Image and Video Library", "dry_run": dry_run,
              "discovered": discovered, "candidates": len(candidates), "eligible": 0,
              "rejected": len(rejected), "queued": 0, "rejections": rejected,
              "errors": errors, "items": []}
    for candidate in candidates:
        item = {"nasa_id": candidate.nasa_id, "title": candidate.title,
                "description": candidate.description, "creator": candidate.creator,
                "center": candidate.center, "date_created": candidate.created,
                "keywords": list(candidate.keywords), "source_url": candidate.source_url,
                "asset_url": candidate.asset_url, "attribution": candidate.attribution,
                "attribution_required": True, "rights_flags": list(candidate.rights_flags),
                "rights_policy": NASA_POLICY_URL, "rights_gate": "manual item review required"}
        report["items"].append(item)
        row = registered.get(candidate.source_name.casefold())
        try:
            if row is None:
                raise RightsError("NASA API metadata has no item license; manually verify and approve rights first.")
            authorize_video(candidate.source_name, rights_path)
            if row["platform"].casefold() != "nasa image and video library":
                raise RightsError("Rights register platform does not match NASA.")
            if row["channel_url"].rstrip("/") != candidate.source_url.rstrip("/"):
                raise RightsError("Rights register source URL does not match this NASA item.")
            if candidate.rights_flags and "third-party permission" not in row["notes"].casefold():
                raise RightsError("Item has third-party rights indicators; document explicit third-party permission in notes.")
        except RightsError as exc:
            report["rejected"] += 1
            report["rejections"].append({"nasa_id": candidate.nasa_id,
                                         "reason": "rights_not_approved", "detail": str(exc)})
            item["rights_gate"] = str(exc)
            continue
        extension = Path(urllib.parse.urlparse(candidate.asset_url).path).suffix.lower()
        local_path = (downloads / ("nasa-" + hashlib.sha256(candidate.nasa_id.encode()).hexdigest()[:16] + extension)).resolve()
        if candidate.source_name.casefold() in queued_sources or str(local_path).casefold() in queued_paths:
            report["rejected"] += 1
            report["rejections"].append({"nasa_id": candidate.nasa_id, "reason": "already_queued"})
            item["rights_gate"] = "manually approved; already queued"
            continue
        report["eligible"] += 1
        item["rights_gate"] = "manually approved"
        if dry_run:
            continue
        temporary = local_path.with_suffix(local_path.suffix + ".part")
        try:
            authorize_video(candidate.source_name, rights_path)
            if downloader:
                downloader(candidate.asset_url, temporary)
            else:
                download_url(candidate.asset_url, temporary, allowed_hosts={ASSET_HOST},
                             timeout=download_timeout, retries=retries)
            authorize_video_file(temporary, candidate.source_name, rights_path)
            os.replace(temporary, local_path)
            authorize_video_file(local_path, candidate.source_name, rights_path)
            queue_rows.append({"video_path": str(local_path), "source_name": candidate.source_name})
            _save_rows(queue_path, QUEUE_FIELDS, queue_rows)
            queued_sources.add(candidate.source_name.casefold())
            queued_paths.add(str(local_path).casefold())
            report["queued"] += 1
            if logger:
                logger.info(json.dumps({"event": "nasa_queued", "nasa_id": candidate.nasa_id}))
        except Exception as exc:
            report["errors"].append({"nasa_id": candidate.nasa_id, "error": str(exc)})
            temporary.unlink(missing_ok=True)
            if logger:
                logger.error(json.dumps({"event": "nasa_download_error", "nasa_id": candidate.nasa_id, "error": str(exc)}))
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
