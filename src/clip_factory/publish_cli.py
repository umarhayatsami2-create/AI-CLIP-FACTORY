"""Schedule or execute explicitly authorized social posts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .publishing import DEFAULT_JOBS, run_due_jobs, schedule_post


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Schedule or submit only human-approved clips through official platform APIs."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    schedule = sub.add_parser("schedule", help="Create an explicitly authorized local publish job.")
    schedule.add_argument("review", type=Path)
    schedule.add_argument("--platform", required=True, choices=("youtube", "tiktok", "instagram"))
    schedule.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    schedule.add_argument("--at", required=True, help="Future ISO-8601 timestamp including timezone.")
    schedule.add_argument("--jobs", type=Path, default=DEFAULT_JOBS)
    schedule.add_argument("--title")
    schedule.add_argument("--caption")
    schedule.add_argument("--privacy", default="PUBLIC_TO_EVERYONE")
    schedule.add_argument("--instagram-media-url")
    schedule.add_argument("--authorize-this-post", action="store_true",
                          help="Record your explicit authorization for this exact clip/platform/time.")
    due = sub.add_parser("due", help="Submit only due jobs previously authorized by schedule.")
    due.add_argument("--jobs", type=Path, default=DEFAULT_JOBS)
    args = parser.parse_args()
    if args.command == "schedule":
        if not args.authorize_this_post:
            parser.error("scheduling requires --authorize-this-post")
        job = schedule_post(
            review_path=args.review, rights_csv=args.rights, platform=args.platform,
            schedule_at=args.at, jobs_path=args.jobs, authorized_by_operator=True,
            title=args.title, caption=args.caption, privacy_level=args.privacy,
            instagram_media_url=args.instagram_media_url,
        )
        print(json.dumps({"scheduled": job}, indent=2))
        return
    report = run_due_jobs(jobs_path=args.jobs)
    print(json.dumps(report, indent=2))
    if report.get("errors") or any(item["status"] != "submitted" for item in report["results"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
