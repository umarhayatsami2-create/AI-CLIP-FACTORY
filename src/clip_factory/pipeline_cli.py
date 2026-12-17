"""CLI for the end-to-end local production run."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from .discovery import CATEGORIES
from .pipeline import run_pipeline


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
        description="Discover rights-approved media, download it, and produce up to three review clips."
    )
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--manifest", type=Path, default=Path("config/daily_queue.csv"))
    parser.add_argument("--downloads", type=Path, default=Path("inputs/discovered"))
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--state", type=Path, default=Path("state/production.json"))
    parser.add_argument("--reports", type=Path, default=Path("reports"))
    parser.add_argument("--per-query", type=int, default=3)
    parser.add_argument("--category", action="append", choices=sorted(CATEGORIES))
    parser.add_argument("--dry-run", action="store_true",
                        help="Search only; no downloads, queue writes, or clip processing.")
    args = parser.parse_args()
    if not 1 <= args.per_query <= 50:
        parser.error("--per-query must be between 1 and 50")
    categories = ({key: CATEGORIES[key] for key in args.category}
                  if args.category else None)
    logger = logging.getLogger("clip_factory.pipeline")
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    logger.addHandler(handler)
    summary = run_pipeline(
        rights_csv=args.rights, manifest_csv=args.manifest, download_dir=args.downloads,
        output_dir=args.output, state_path=args.state, report_dir=args.reports,
        dry_run=args.dry_run, per_query=args.per_query, categories=categories, logger=logger,
    )
    print(json.dumps(summary, indent=2))
    if summary["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
