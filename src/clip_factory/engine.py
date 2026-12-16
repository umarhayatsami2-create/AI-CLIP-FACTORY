"""Local, rights-gated transcription and vertical clip production."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .rights import authorize_video_file


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class ClipConfig:
    min_seconds: float = 15
    max_seconds: float = 60
    clip_count: int = 3
    padding_seconds: float = 1.5
    keywords: tuple[str, ...] = (
        "wow", "amazing", "important", "because", "secret", "surprising",
        "mistake", "learn", "finally", "best", "worst", "why",
    )


class LocalTranscriber:
    def __init__(self, model_name: str = "base", device: str = "cpu"):
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("Install the local transcription extra: pip install -e '.[transcription]'") from exc
        self.model = WhisperModel(model_name, device=device, compute_type="int8")

    def transcribe(self, video_path: Path) -> list[Segment]:
        segments, _ = self.model.transcribe(str(video_path), vad_filter=True)
        return [Segment(float(item.start), float(item.end), item.text.strip()) for item in segments]


def _run(command: list[str]) -> str:
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    return result.stdout


def probe_video(path: Path, ffprobe: str = "ffprobe") -> dict:
    raw = _run([ffprobe, "-v", "error", "-show_streams", "-show_format",
                "-of", "json", str(path)])
    return json.loads(raw)


def select_moments(segments: Iterable[Segment], config: ClipConfig,
                   duration: float) -> list[tuple[float, float, str]]:
    """Rank transcript windows by configurable keyword hits and useful duration."""
    rows = list(segments)
    candidates: list[tuple[float, float, float, str]] = []
    for index, segment in enumerate(rows):
        start = max(0.0, segment.start - config.padding_seconds)
        end = min(duration, max(segment.end + config.padding_seconds,
                                start + config.min_seconds))
        if end - start < config.min_seconds:
            continue
        if end - start > config.max_seconds:
            end = start + config.max_seconds
        text = " ".join(
            part.text for part in rows
            if part.start < end and part.end > start
        ).strip()
        if not text:
            continue
        lower = text.casefold()
        hits = sum(len(re.findall(r"\b" + re.escape(word.casefold()) + r"\b", lower))
                   for word in config.keywords if word.strip())
        density = min(len(text.split()) / max(end - start, 1), 3)
        score = hits * 2 + density
        candidates.append((score, start, end, text))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    selected: list[tuple[float, float, str]] = []
    for _, start, end, text in candidates:
        if all(end <= old_start or start >= old_end for old_start, old_end, _ in selected):
            selected.append((start, end, text))
        if len(selected) >= config.clip_count:
            break
    return sorted(selected)


def _srt_time(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def write_srt(segments: Iterable[Segment], start: float, end: float, destination: Path) -> None:
    relevant = [item for item in segments if item.start < end and item.end > start and item.text]
    entries = []
    for index, item in enumerate(relevant, 1):
        cue_start = max(0, item.start - start)
        cue_end = min(end - start, item.end - start)
        if cue_end <= cue_start:
            continue
        entries.append(f"{index}\n{_srt_time(cue_start)} --> {_srt_time(cue_end)}\n{item.text}\n")
    destination.write_text("\n".join(entries), encoding="utf-8")


def _filter_path(path: Path) -> str:
    value = path.resolve().as_posix()
    return value.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render_clip(source: Path, start: float, end: float, subtitle: Path,
                destination: Path, ffmpeg: str = "ffmpeg") -> None:
    video_filter = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,"
        f"subtitles='{_filter_path(subtitle)}'"
    )
    _run([
        ffmpeg, "-y", "-ss", f"{start:.3f}", "-i", str(source),
        "-t", f"{end - start:.3f}", "-vf", video_filter,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
        str(destination),
    ])


def check_output(path: Path, ffprobe: str = "ffprobe", ffmpeg: str = "ffmpeg",
                 subtitle_path: Path | None = None) -> dict:
    data = probe_video(path, ffprobe)
    video_streams = [stream for stream in data.get("streams", [])
                     if stream.get("codec_type") == "video"]
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"Output file is empty: {path}")
    if not video_streams:
        raise ValueError(f"No video stream found: {path}")
    stream = video_streams[0]
    if int(stream.get("width", 0)) != 1080 or int(stream.get("height", 0)) != 1920:
        raise ValueError(f"Output is not 1080x1920 portrait: {path}")
    duration = float(data.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"Output duration is invalid: {path}")
    if not any(item.get("codec_type") == "audio" for item in data.get("streams", [])):
        raise ValueError(f"No audio stream found: {path}")
    subtitle_path = subtitle_path or path.with_suffix(".srt")
    if not subtitle_path.is_file() or subtitle_path.stat().st_size == 0:
        raise ValueError(f"Subtitle file is missing or empty: {subtitle_path}")
    _run([ffmpeg, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"])
    return {"duration_seconds": duration, "width": 1080, "height": 1920,
            "has_audio": True, "has_subtitles": True,
            "size_bytes": path.stat().st_size}


def process_video(
    video_path: str | Path,
    source_name: str,
    rights_csv: str | Path,
    output_dir: str | Path,
    *,
    transcriber: object | None = None,
    config: ClipConfig = ClipConfig(),
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> list[dict]:
    source_path = Path(video_path)
    authorized = authorize_video_file(source_path, source_name, rights_csv)
    if shutil.which(ffmpeg) is None:
        raise RuntimeError(f"FFmpeg executable not found: {ffmpeg}")
    if shutil.which(ffprobe) is None:
        raise RuntimeError(f"FFprobe executable not found: {ffprobe}")
    metadata = probe_video(source_path, ffprobe)
    duration = float(metadata.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Input video has invalid duration.")
    transcriber = transcriber or LocalTranscriber()
    segments = transcriber.transcribe(source_path)
    moments = select_moments(segments, config, duration)
    if not moments:
        raise ValueError("No usable moments found; no clips were generated.")
    destination_dir = Path(output_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for index, (start, end, text) in enumerate(moments, 1):
        stem = f"{source_path.stem}_clip_{index:02d}"
        video_out = destination_dir / f"{stem}.mp4"
        subtitle_out = destination_dir / f"{stem}.srt"
        write_srt(segments, start, end, subtitle_out)
        render_clip(source_path, start, end, subtitle_out, video_out, ffmpeg)
        quality = check_output(video_out, ffprobe, ffmpeg, subtitle_out)
        review = {
            "status": "pending_review",
            "source_name": authorized.source_name,
            "source_file": str(source_path.resolve()),
            "start_seconds": start,
            "end_seconds": end,
            "transcript_excerpt": text,
            "video_file": video_out.name,
            "subtitle_file": subtitle_out.name,
            "quality": quality,
        }
        review_path = destination_dir / f"{stem}.review.json"
        review_path.write_text(json.dumps(review, indent=2), encoding="utf-8")
        results.append(review)
    return results
