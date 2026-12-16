"""Daily production command."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .daily import run_daily


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local daily clip workflow.")
    parser.add_argument("--manifest", type=Path, default=Path("config/daily_queue.csv"))
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--state", type=Path, default=Path("state/production.json"))
    args = parser.parse_args()
    report = run_daily(args.manifest, args.rights, args.output, args.state)
    print(json.dumps(report, indent=2))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
