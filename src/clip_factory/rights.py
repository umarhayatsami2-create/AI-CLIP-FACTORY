"""Fail-closed rights checks for locally supplied video files."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path


class RightsError(ValueError):
    """Raised when a video lacks documented reuse permission."""


@dataclass(frozen=True)
class ApprovedSource:
    source_name: str
    platform: str
    channel_url: str
    permission_type: str
    permission_evidence: str
    allowed_use: str
    attribution_required: str
    approved: str
    notes: str = ""
    expires_on: str = ""


def _truthy(value: str) -> bool:
    return value.strip().casefold() in {"true", "yes", "1", "approved"}


def _allowed_actions(value: str) -> set[str]:
    normalized = value.casefold().replace("_", " ").replace("-", " ")
    return {part.strip() for part in normalized.replace(",", " ").replace(";", " ").split()}


def load_approved_sources(csv_path: str | Path) -> list[ApprovedSource]:
    """Load the rights register; malformed files fail closed."""
    try:
        with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {
                "source_name", "platform", "channel_url", "permission_type",
                "permission_evidence", "allowed_use", "attribution_required", "approved",
            }
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                raise RightsError("Rights register is missing required columns.")
            return [
                ApprovedSource(**{
                    field: (row.get(field) or "").strip()
                    for field in ApprovedSource.__dataclass_fields__
                })
                for row in reader
            ]
    except (OSError, csv.Error, TypeError) as exc:
        raise RightsError(f"Could not read rights register: {exc}") from exc


def authorize_video(source_name: str, csv_path: str | Path, *,
                    today: date | None = None) -> ApprovedSource:
    """Authorize editing and reposting only with explicit current documentation."""
    matches = [
        item for item in load_approved_sources(csv_path)
        if item.source_name.casefold() == source_name.strip().casefold()
    ]
    if len(matches) != 1:
        raise RightsError("Source must match exactly one rights-register entry.")
    source = matches[0]
    if not _truthy(source.approved):
        raise RightsError("Source is not explicitly approved.")
    if not source.permission_type or not source.permission_evidence or not source.channel_url:
        raise RightsError("Permission type, evidence, and source URL are required.")
    actions = _allowed_actions(source.allowed_use)
    if not {"edit", "repost"}.issubset(actions):
        raise RightsError("Permission must explicitly allow both edit and repost.")
    if source.expires_on:
        try:
            expiry = date.fromisoformat(source.expires_on)
        except ValueError as exc:
            raise RightsError("Permission expiry must use YYYY-MM-DD.") from exc
        if expiry < (today or date.today()):
            raise RightsError("Documented permission has expired.")
    return source


def authorize_video_file(video_path: str | Path, source_name: str,
                         csv_path: str | Path, *,
                         today: date | None = None) -> ApprovedSource:
    """Check the input file exists, then require its source to be authorized."""
    path = Path(video_path)
    if not path.is_file():
        raise RightsError("Video file does not exist or is not a regular file.")
    return authorize_video(source_name, csv_path, today=today)
