"""Command-line entry point for local video processing."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .engine import ClipConfig, process_video


def main() -> None:
    parser = argparse.ArgumentParser(description="Create local, rights-checked vertical clips.")
    parser.add_argument("video", type=Path, help="Creator-provided local video file")
    parser.add_argument("--source", required=True, help="Exact source_name in the rights register")
    parser.add_argument("--rights", type=Path, default=Path("config/approved_sources.csv"))
    parser.add_argument("--output", type=Path, default=Path("outputs"))
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--min-seconds", type=float, default=15)
    parser.add_argument("--max-seconds", type=float, default=60)
    parser.add_argument("--keyword", action="append", default=None,
                        help="Extra moment-ranking keyword; repeat as needed")
    parser.add_argument("--model", default="base", help="Local Faster-Whisper model size")
    args = parser.parse_args()
    if args.count < 1 or args.min_seconds <= 0 or args.max_seconds < args.min_seconds:
        parser.error("count and durations must be positive; max-seconds must be >= min-seconds")
    config = ClipConfig(
        min_seconds=args.min_seconds,
        max_seconds=args.max_seconds,
        clip_count=args.count,
        keywords=tuple(args.keyword) if args.keyword is not None else ClipConfig().keywords,
    )

    class Transcriber:
        def transcribe(self, path):
            from .engine import LocalTranscriber
            return LocalTranscriber(args.model).transcribe(path)

    results = process_video(args.video, args.source, args.rights, args.output,
                            transcriber=Transcriber(), config=config)
    print(json.dumps({"generated": len(results), "clips": results}, indent=2))


if __name__ == "__main__":
    main()
