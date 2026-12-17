"""Persistent, local daily production ledger and review cap."""
from __future__ import annotations

import csv
import hashlib
import json
import os
from datetime import date
from pathlib import Path
from typing import Callable

from .engine import ClipConfig, process_video
from .file_lock import LockBusy, acquire_process_lock, process_is_alive, release_process_lock
from .rights import RightsError, authorize_video_file

DAILY_TARGET = 3
APPROVAL_LIMIT = 3


def file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_state(path: Path) -> dict:
    if not path.exists():
        return {"days": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("days"), dict):
            raise ValueError("Invalid state structure")
        return data
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Cannot safely read production state {path}: {exc}") from exc


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def run_daily(manifest: str | Path, rights_csv: str | Path, output_dir: str | Path,
              state_path: str | Path, *, run_date: date | None = None,
              processor: Callable = process_video) -> dict:
    """Process authorized manifest entries up to three daily outputs, resumably."""
    run_day = (run_date or date.today()).isoformat()
    manifest_path, rights_path = Path(manifest), Path(rights_csv)
    output_path, ledger_path = Path(output_dir), Path(state_path)
    state = _load_state(ledger_path)
    day_state = state["days"].setdefault(run_day, {"items": {}, "approved": []})
    report = {"date": run_day, "created": 0, "rejected": 0,
              "pending_review": 0, "errors": []}
    lock_path = ledger_path.with_suffix(ledger_path.suffix + ".lock")
    try:
        lock_fd, stale_lock_recovered = acquire_process_lock(lock_path)
    except LockBusy as exc:
        report["errors"].append(str(exc))
        return report
    if day_state.get("running"):
        old_pid = day_state.get("running_pid")
        if stale_lock_recovered or not process_is_alive(old_pid):
            day_state["running"] = False
            day_state.pop("running_pid", None)
        else:
            release_process_lock(lock_path, lock_fd)
            report["errors"].append(f"Daily run is already active in process {old_pid}.")
            return report
    day_state["running"] = True
    day_state["running_pid"] = os.getpid()
    _save_state(ledger_path, state)
    try:
        with manifest_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames or not {"video_path", "source_name"}.issubset(reader.fieldnames):
                raise ValueError("Manifest requires video_path and source_name columns.")
            entries = list(reader)
        for entry in entries:
            try:
                video = Path(entry["video_path"].strip())
                source = entry["source_name"].strip()
                authorized = authorize_video_file(video, source, rights_path)
                if len(day_state["items"]) >= DAILY_TARGET:
                    continue
                fingerprint = file_fingerprint(video)
                if any(item.get("fingerprint") == fingerprint
                       for item in day_state["items"].values()):
                    continue
                remaining = DAILY_TARGET - len(day_state["items"])
                config = ClipConfig(clip_count=remaining)
                clips = processor(video, source, rights_path, output_path, config=config)
                if not clips:
                    continue
                for clip in clips[:remaining]:
                    key = f"{fingerprint}:{clip['start_seconds']:.3f}:{clip['end_seconds']:.3f}"
                    if key in day_state["items"]:
                        continue
                    review_file = output_path / clip["review_file"] if clip.get("review_file") else None
                    if review_file is None:
                        review_file = output_path / (Path(clip["video_file"]).stem + ".review.json")
                    day_state["items"][key] = {
                        "status": "pending_review",
                        "source_name": authorized.source_name,
                        "fingerprint": fingerprint,
                        "review_file": str(review_file),
                    }
                    report["created"] += 1
                    report["pending_review"] += 1
                _save_state(ledger_path, state)
            except RightsError as exc:
                report["rejected"] += 1
                report["errors"].append(f"{entry.get('video_path', '')}: rights rejected: {exc}")
            except ValueError as exc:
                report["rejected"] += 1
                report["errors"].append(f"{entry.get('video_path', '')}: quality/input rejected: {exc}")
            except Exception as exc:
                report["errors"].append(f"{entry.get('video_path', '')}: {type(exc).__name__}: {exc}")
    finally:
        day_state["running"] = False
        day_state.pop("running_pid", None)
        day_state["last_report"] = report
        _save_state(ledger_path, state)
        release_process_lock(lock_path, lock_fd)
    report["approved"] = len(day_state.get("approved", []))
    report["pending_review"] = sum(
        item.get("status") == "pending_review" for item in day_state["items"].values()
    )
    report["target"] = DAILY_TARGET
    report_path = output_path / f"daily-report-{run_day}.json"
    output_path.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def approve_review(review_path: str | Path, state_path: str | Path,
                   *, run_date: date | None = None) -> None:
    """Mark a review approved only while that date's approval cap has room."""
    review_file = Path(review_path)
    review = json.loads(review_file.read_text(encoding="utf-8"))
    if review.get("status") != "pending_review":
        raise ValueError("Only clips pending human review can be approved.")
    day = (run_date or date.today()).isoformat()
    state_file = Path(state_path)
    state = _load_state(state_file)
    day_state = state["days"].setdefault(day, {"items": {}, "approved": []})
    approvals = day_state.setdefault("approved", [])
    if len(approvals) >= APPROVAL_LIMIT:
        raise ValueError(f"Daily approval limit of {APPROVAL_LIMIT} clips reached.")
    key = str(review_file.resolve())
    if key in approvals:
        raise ValueError("Clip is already counted as approved today.")
    review["status"] = "approved"
    review_file.write_text(json.dumps(review, indent=2), encoding="utf-8")
    approvals.append(key)
    for item in day_state.get("items", {}).values():
        if Path(item.get("review_file", "")).resolve() == review_file.resolve():
            item["status"] = "approved"
    _save_state(state_file, state)
    report_file = review_file.parent / f"daily-report-{day}.json"
    if report_file.is_file():
        report = json.loads(report_file.read_text(encoding="utf-8"))
        report["approved"] = len(approvals)
        report["pending_review"] = max(0, report.get("pending_review", 0) - 1)
        report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
