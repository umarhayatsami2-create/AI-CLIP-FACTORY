"""One-run local coordinator for discovery, approved downloads, and daily clipping."""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Callable

from .daily import run_daily
from .discovery import discover_and_queue as discover_commons
from .internet_archive import discover_and_queue as discover_archive
from .nasa import discover_and_queue as discover_nasa


def run_pipeline(*, rights_csv: str | Path, manifest_csv: str | Path,
                 download_dir: str | Path, output_dir: str | Path, state_path: str | Path,
                 report_dir: str | Path, dry_run: bool = False, per_query: int = 5,
                 categories: dict | None = None, logger: logging.Logger | None = None,
                 processor: Callable | None = None) -> dict:
    run_day = date.today().isoformat()
    report_root = Path(report_dir)
    report_root.mkdir(parents=True, exist_ok=True)
    shared = {
        "rights_csv": rights_csv, "manifest_csv": manifest_csv,
        "dry_run": dry_run, "per_query": per_query, "categories": categories,
        "logger": logger,
    }
    source_reports = {}
    errors = []
    sources = (
        ("commons", discover_commons, {"download_dir": Path(download_dir) / "commons",
                                      "report_path": report_root / "commons.json"}),
        ("internet_archive", discover_archive, {"download_dir": Path(download_dir) / "internet-archive",
                                                 "report_path": report_root / "internet-archive.json"}),
        ("nasa", discover_nasa, {"download_dir": Path(download_dir) / "nasa",
                                  "report_path": report_root / "nasa.json"}),
    )
    for name, connector, paths in sources:
        if logger:
            logger.info(json.dumps({"event": "source_started", "source": name}))
        options = dict(shared)
        if name == "commons":
            options.update(request_timeout=30, retries=3)
        elif name == "internet_archive":
            options.update(request_timeout=20, download_timeout=300, retries=3)
        else:
            options.update(timeout=30, download_timeout=300, retries=3)
        try:
            source_report = connector(**options, **paths)
            source_reports[name] = source_report
            errors.extend({"source": name, **item} for item in source_report.get("errors", []))
        except Exception as exc:
            error = {"source": name, "error": f"{type(exc).__name__}: {exc}"}
            errors.append(error)
            if logger:
                logger.exception(json.dumps({"event": "source_failed", **error}))
    daily = None
    if not dry_run:
        if logger:
            logger.info(json.dumps({"event": "daily_processing_started", "date": run_day}))
        daily_options = {} if processor is None else {"processor": processor}
        daily = run_daily(manifest_csv, rights_csv, output_dir, state_path, **daily_options)
        errors.extend({"source": "daily", "error": item} for item in daily.get("errors", []))
    summary = {
        "date": run_day, "dry_run": dry_run, "sources": source_reports,
        "daily": daily, "errors": errors,
        "publishing": "disabled until separately authorized and configured",
    }
    destination = report_root / f"pipeline-{run_day}.json"
    destination.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if logger:
        logger.info(json.dumps({"event": "pipeline_completed", "date": run_day,
                                "errors": len(errors), "dry_run": dry_run}))
    return summary
