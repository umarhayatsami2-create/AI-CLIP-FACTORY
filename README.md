# AI-CLIP-FACTORY

A local, rights-gated video clipping tool for creator-provided files. It transcribes locally, selects transcript moments, renders 9:16 clips with subtitles, checks output quality, and leaves every clip awaiting human review.

## Safety and cost rules

- Every input must match exactly one approved source and documented permission for editing and reposting in `config/approved_sources.csv`.
- The tool never downloads footage, bypasses restrictions, publishes clips, or runs in the cloud.
- Faster-Whisper runs locally on CPU. Its model weights are downloaded by the user the first time they run it; no paid service or API is involved.
- FFmpeg and FFprobe must be installed separately from a trusted FFmpeg distribution.
- No paid APIs, subscriptions, credits, billing, or automatic purchases.

## Windows setup

Install Python 3.10+, Git, and FFmpeg. Confirm `ffmpeg -version` and `ffprobe -version` work in PowerShell. Then, from this repository folder:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[test,transcription]"
python -m pytest
```

The first transcription run downloads the open-source Faster-Whisper model weights (default: `base`) to the local machine. This uses network access but no paid API or account. Keep adequate disk space available.

## Approve a source

The register is empty by default. Add a row only after documenting permission. Required fields include a verifiable permission reference, source URL, explicit `edit` and `repost` uses, and `approved=true` after a person reviews the evidence. Record any expiry date and attribution requirements. The software checks these declarations but cannot verify the authenticity or legal sufficiency of evidence.

## Import and create clips

1. Obtain a video file directly from a creator who has authorized its use. Do not use this tool to download from a platform.
2. Add and review that source's rights record as described above.
3. In PowerShell, activate the environment and run:

```powershell
clip-factory "C:\Videos\creator-provided.mp4" --source "Approved Creator" --rights config/approved_sources.csv --output outputs --count 3 --min-seconds 15 --max-seconds 60
```

The tool checks rights before invoking FFmpeg, FFprobe, or transcription. It emits MP4 clips, SRT subtitles, and a JSON review record for each result. Outputs are 1080x1920, with subtitles burned in and also provided as SRT sidecars.

Selection ranks transcript windows by configurable keyword hits and speech density, avoids overlapping selected windows, and returns up to the requested count. Customize ranking terms with repeated `--keyword` options; this replaces the defaults.

## Human review

Every review JSON has `"status": "pending_review"`. Inspect the clip, subtitles, context, rights, attribution, and quality yourself before treating it as approved. This tool does not approve or publish clips.

Quality checks verify that each rendered file is non-empty, has 1080x1920 video, a positive duration, and an audio stream. A failed check raises an error; review JSON is written only after a clip passes.

## Current scope

This is a local processing tool only. There is no source discovery, cloud scheduling, Google Drive integration, or publishing.
