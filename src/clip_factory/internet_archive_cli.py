"""CLI for rights-gated Internet Archive discovery."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .internet_archive import CATEGORIES, discover_and_queue


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        try:
            payload = json.loads(record.getMessage())
        except json.JSONDecodeError:
            payload = {"message": record.getMessage()}
        payload["level"] = record.levelname.lower()
        return json.dumps(payload)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Search Internet Archive and queue only manually rights-approved videos."
    )
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--manifest", type=Path, default=Path("config/daily_queue.csv"))
    parser.add_argument("--downloads", type=Path, default=Path("inputs/internet-archive"))
    parser.add_argument("--report", type=Path, default=Path("reports/internet-archive-latest.json"))
    parser.add_argument("--per-query", type=int, default=5)
    parser.add_argument("--request-timeout", type=float, default=20,
                        help="Total seconds allowed per API request, including response body reads.")
    parser.add_argument("--download-timeout", type=float, default=300,\n                        help="Total seconds allowed for each media download, including body reads.")\n    parser.add_argument("--retries", type=int, default=3,
                        help="Retry attempts per request (maximum 5).")
    parser.add_argument("--category", action="append", choices=sorted(CATEGORIES),
                        help="Limit categories; repeat to choose several.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Search and report only; do not download or modify local CSVs.")
    args = parser.parse_args()
    if not 1 <= args.per_query <= 50:
        parser.error("--per-query must be between 1 and 50")
    if args.request_timeout <= 0:
        parser.error("--request-timeout must be positive")
    if args.download_timeout <= 0:\n        parser.error("--download-timeout must be positive")\n    if not 1 <= args.retries <= 5:
        parser.error("--retries must be between 1 and 5")
    categories = {key: CATEGORIES[key] for key in args.category} if args.category else CATEGORIES
    logger = logging.getLogger("clip_factory.internet_archive")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    try:
        report = discover_and_queue(
            rights_csv=args.rights, manifest_csv=args.manifest,
            download_dir=args.downloads, report_path=args.report,
            dry_run=args.dry_run, per_query=args.per_query,
            request_timeout=args.request_timeout, download_timeout=args.download_timeout,\n            retries=args.retries,
            categories=categories, logger=logger,
        )
    except Exception as exc:
        logger.error(json.dumps({"event": "discovery_failed", "error": str(exc)}))
        raise SystemExit(1) from exc
    print(json.dumps(report, indent=2))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
