"""Interactive human approval for generated clip review records."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .daily import approve_review


def main() -> None:
    parser = argparse.ArgumentParser(description="Approve one finished clip after reviewing it.")
    parser.add_argument("review", type=Path)
    parser.add_argument("--state", type=Path, default=Path("state/production.json"))
    args = parser.parse_args()
    print("Review the video, subtitles, source rights, attribution, and quality before continuing.")
    if input("Type APPROVE to record human approval: ").strip() != "APPROVE":
        raise SystemExit("Approval cancelled.")
    approve_review(args.review, args.state)
    print(json.dumps({"approved": str(args.review)}))


if __name__ == "__main__":
    main()
