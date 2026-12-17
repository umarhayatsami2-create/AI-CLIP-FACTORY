"""CLI for local Wikimedia Commons discovery."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .discovery import CATEGORIES, discover_and_queue


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({
            "level": record.levelname.lower(),
            "message": record.getMessage(),
        })


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Find reusable Wikimedia Commons videos and queue verified files."
    )
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--manifest", type=Path, default=Path("config/daily_queue.csv"))
    parser.add_argument("--downloads", type=Path, default=Path("inputs/commons"))
    parser.add_argument("--report", type=Path, default=Path("reports/discovery-latest.json"))
    parser.add_argument("--per-query", type=int, default=5)
    parser.add_argument("--request-timeout", type=float, default=30)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--category", action="append", choices=sorted(CATEGORIES),
                        help="Limit categories; repeat to select several.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Search and report only; do not download or modify registers.")
    args = parser.parse_args()
    if args.per_query < 1 or args.per_query > 50:
        parser.error("--per-query must be between 1 and 50")
    if args.request_timeout <= 0 or not 1 <= args.retries <= 5:
        parser.error("request-timeout must be positive and retries must be between 1 and 5")
    selected = {key: CATEGORIES[key] for key in args.category} if args.category else CATEGORIES
    logger = logging.getLogger("clip_factory.discovery")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    try:
        report = discover_and_queue(
            rights_csv=args.rights, manifest_csv=args.manifest,
            download_dir=args.downloads, report_path=args.report,
            dry_run=args.dry_run, per_query=args.per_query,
            request_timeout=args.request_timeout, retries=args.retries,
            categories=selected, logger=logger,
        )
    except Exception as exc:
        logger.error(json.dumps({"event": "discovery_failed", "error": str(exc)}))
        raise SystemExit(1) from exc
    print(json.dumps(report, indent=2))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
