"""Command-line interface for NASA video discovery."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .nasa import CATEGORIES, discover_and_queue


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
        description="Discover NASA video assets; queue only manually rights-approved items."
    )
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--manifest", type=Path, default=Path("config/daily_queue.csv"))
    parser.add_argument("--downloads", type=Path, default=Path("inputs/nasa"))
    parser.add_argument("--report", type=Path, default=Path("reports/nasa-discovery.json"))
    parser.add_argument("--per-query", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--download-timeout", type=float, default=300)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--category", action="append", choices=sorted(CATEGORIES))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.per_query <= 50:
        parser.error("--per-query must be between 1 and 50")
    if args.timeout <= 0 or args.download_timeout <= 0:
        parser.error("timeouts must be positive")
    if not 1 <= args.retries <= 5:
        parser.error("--retries must be between 1 and 5")
    categories = {key: CATEGORIES[key] for key in args.category} if args.category else CATEGORIES
    logger = logging.getLogger("clip_factory.nasa")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    report = discover_and_queue(
        rights_csv=args.rights, manifest_csv=args.manifest, download_dir=args.downloads,
        report_path=args.report, dry_run=args.dry_run, per_query=args.per_query,
        timeout=args.timeout, download_timeout=args.download_timeout, retries=args.retries,
        categories=categories, logger=logger,
    )
    print(json.dumps(report, indent=2))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
