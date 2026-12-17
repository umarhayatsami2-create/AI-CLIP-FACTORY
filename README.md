# AI-CLIP-FACTORY

A local, rights-gated video production pipeline. It discovers media through Wikimedia Commons, Internet Archive, and NASA's Image and Video Library; downloads only after a person approves documented reuse rights; creates vertical clips with local transcription and subtitles; then leaves every result pending human review.

## Safety and cost rules

- Every input must match exactly one approved source and documented permission for editing and reposting in `config/approved_sources.csv`.
- Downloads use official source APIs and require a matching, human-approved rights-register entry. Discovery never writes or approves rights records.
- No clips are published unless a person has approved the clip, rechecked rights, and explicitly authorized a scheduled platform post.
- Production and scheduled publishing run on your computer. There is no cloud worker or storage service in this project; the computer must be on at run time.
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

Every review JSON starts with `"status": "pending_review"`. Inspect the clip, subtitles, context, rights, attribution, and quality. Only then run `clip-factory-approve <review.json> --state state/production.json` and type `APPROVE` at the prompt. Approval never publishes a clip.

Quality checks verify that each rendered file is non-empty, has 1080x1920 video, a positive duration, and an audio stream. A failed check raises an error; review JSON is written only after a clip passes.

## Daily production

Put creator-provided local files and exact approved source names in `config/daily_queue.csv`. Use absolute Windows paths when possible:

```csv
video_path,source_name
C:\\Videos\\creator-file.mp4,Approved Creator
```

Run the daily batch manually:

```powershell
clip-factory-daily --manifest config/daily_queue.csv --rights config/approved_sources.csv --output outputs --state state/production.json
```

The runner aims for three successful clips per calendar day, never asks the processor for more than the remaining daily capacity, rechecks rights for every source, and resumes from its local JSON state. It writes a `daily-report-YYYY-MM-DD.json` containing created, rejected, pending-review and error counts. Keep the output and state folders; deleting state removes duplicate and daily-cap tracking. Do not edit the state file while a run is active.

To schedule it on Windows, open **Task Scheduler** → **Create Basic Task**, choose **Daily**, and set the action to start the `clip-factory-daily` executable from the project virtual environment. Set the task's **Start in** folder to the repository root and add the manifest, rights, output, and state arguments above. In task properties, choose **Run task as soon as possible after a scheduled start is missed**. The computer must be powered on and the user session available when the task runs; Task Scheduler cannot run this local workflow while the computer is switched off.

Each review JSON remains `pending_review`. If you manually approve files, use `approve_review` in the Python API; it enforces a maximum of three approvals per date. This local review counter is not a publishing approval or platform action.

## Live discovery

The Commons connector searches the official MediaWiki Action API across funny, animal, entertainment, science, technology, sports, education, unusual-event, and storytelling queries. It reads each file's MIME type, source page, original download URL, creator, license, attribution, dimensions, and description. The ranking uses only category text match, description richness, and source dimensions; it does not invent or use view counts or trend data.

Only video files with an allowlisted CC BY, CC BY-SA, CC0, or public-domain label, matching official license evidence URL, source attribution metadata when required, and valid Commons URLs can be queued. Other licenses and incomplete metadata are rejected. License metadata is an upstream Commons record, so review the file page and rights evidence before using a clip.

Preview without downloads or file changes:

```powershell
clip-factory-discover --dry-run --report reports/discovery-preview.json --per-query 5
```

Search and queue eligible creator-reusable downloads:

```powershell
clip-factory-discover --report reports/discovery-latest.json --per-query 5
```

Optionally restrict categories by repeating `--category`, for example `--category animals --category science`. Videos are downloaded only from the `upload.wikimedia.org` URL returned by the API, and only after a human has created and approved a rights-register entry matching the exact file, source URL, license, evidence URL, and edit/repost permissions. Discovery never writes or approves rights records. The connector rechecks authorization before download, after download, and the production engine checks the rights gate again before processing. Unapproved candidates appear in the report for manual review and are not downloaded or queued.

Schedule discovery locally in Windows Task Scheduler: create a daily task, set **Program/script** to `<repo>\\.venv\\Scripts\\clip-factory-discover.exe`, set **Start in** to the repository root, and add arguments such as `--report reports/discovery-latest.json --per-query 5`. Enable **Run task as soon as possible after a scheduled start is missed**. The computer must be on and available when the task runs. Discovery logs are structured JSON lines; the discovery report is JSON.

The discovery commands themselves do not publish. There is no cloud scheduling, Drive integration, or automatic media hosting.

## Internet Archive discovery

The Internet Archive connector uses its official [Advanced Search API](https://archive.org/advancedsearch.php) and [Metadata API](https://archive.org/developers/metadata.html). Search covers the configured funny, animals, entertainment, science, technology, sports, education, unusual-events, and storytelling categories. It reads item identifiers, titles, creators, descriptions, license URLs, item access flags, and downloadable file names, formats, and sizes.

Public access does not grant reuse rights. Internet Archive explains that uploader-provided rights information is not guaranteed and that users must ensure reuse is lawful ([Internet Archive FAQ](https://help.archive.org/help/rights/)). Therefore this connector does not add to or modify the rights register and never auto-approves items. A candidate becomes eligible for queueing only when the existing register already has a human-reviewed approved row matching the exact Internet Archive identifier, source URL, allowlisted license name, license evidence URL, and edit/repost permissions. Missing or incompatible licenses, missing creator attribution for attribution-required licenses, restricted items, and unapproved rights rows are rejected.

For an item you have personally reviewed and are authorized to reuse, add a row to `config/approved_sources.csv` with:
- `source_name`: `Internet Archive:ITEM_IDENTIFIER`
- `platform`: `Internet Archive`
- `channel_url`: `https://archive.org/details/ITEM_IDENTIFIER`
- `permission_type`: exact detected license, such as `CC BY 4.0`
- `permission_evidence`: exact license URL returned in the discovery report
- `allowed_use`: `edit repost` only if your review confirms both permissions
- `approved`: `true` only after your manual rights review

Preview search results and rights-gate decisions without downloads or local CSV changes:

```powershell
clip-factory-ia-discover --dry-run --report reports/ia-preview.json --per-query 5
```

Run discovery and queue only manually approved items:

```powershell
clip-factory-ia-discover --report reports/ia-latest.json --per-query 5
```

Limit categories with repeated options such as `--category animals --category science`. API response reads use a total 20-second timeout by default, and media downloads use a total 300-second timeout by default; both include the response body. Configure them with `--request-timeout 20` and `--download-timeout 300`. `--retries 3` bounds attempts (maximum 5) and uses backoff for transient network errors and timeouts. The connector only downloads listed video files through the official `archive.org/download/` endpoint, with timeouts, retry backoff, and file-size verification. It checks the approved rights row before download and rechecks file authorization before queueing. The production engine applies the rights gate again before processing. Structured JSON reports include discovered, eligible, rejected, queued, and error details. No Internet Archive credentials or paid APIs are used.

Internet Archive Advanced Search filters at the API level for the exact supported CC BY 2.0/2.5/3.0/4.0, CC BY-SA 2.0/2.5/3.0/4.0, CC0 1.0, and Public Domain Mark 1.0 license URL patterns. Each category query searches the item's title, subject, or description, and returned results are checked for a local text match before metadata is requested. Repeated identifiers across queries are fetched once per run. These filters only reduce irrelevant requests: item metadata is independently checked against the existing strict license whitelist, and manual rights approval remains required. CC BY-NC, CC BY-ND, and all other licenses are excluded from search and rejected by the authoritative metadata check.

## NASA video discovery

The NASA connector uses NASA's official [Images and Video Library API](https://images.nasa.gov/docs/images.nasa.gov_api_docs.pdf) endpoints for search and asset manifests. NASA's API does not provide an item-specific license field. NASA says its content is generally not under U.S. copyright, but third-party copyright, identifiable-person rights, NASA insignia/identifiers, and endorsement restrictions can apply. Review NASA's [media usage guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/) and the individual item's rights before adding an approved register entry. NASA items without an existing manually approved source entry are not downloaded.

Preview:

```powershell
clip-factory-nasa-discover --dry-run --category science --report reports/nasa-preview.json
```

A NASA rights-register row must use the exact source name `NASA Image and Video Library:<NASA_ID>`, platform `NASA Image and Video Library`, and item URL `https://images.nasa.gov/details/<NASA_ID>`. Record specific permission evidence, explicitly allow edit and repost, set `approved=true` only after your review, and include required creator/source attribution. If NASA metadata indicates third-party rights, document that permission in the notes; otherwise the connector rejects the item.

## Run the full local pipeline

The unified command searches Commons, Internet Archive, and NASA, downloads only entries already authorized by the rights register, queues them, and runs the existing daily clip target. Each source writes a report and structured progress logs. Search results without manual rights approval remain unqueued.

Preview all three sources without downloads, queue changes, rights-register changes, or clip processing:

```powershell
clip-factory-pipeline --dry-run --per-query 3
```

Run discovery and daily production:

```powershell
clip-factory-pipeline --per-query 3
```

It creates up to three clips per day, all pending review. The local ledger prevents duplicate inputs and enforces the cap. A process lock includes its owner PID so a later run can recover a lock left by a process that exited. Search/download failures are reported per source/item; a publishing submission with an ambiguous outcome is marked for reconciliation and is never retried automatically.

To run daily, create a Windows Task Scheduler task that starts the virtual environment's `clip-factory-pipeline.exe`, with the repository as **Start in** and arguments such as `--per-query 3`. Select **Run task as soon as possible after a scheduled start is missed**. The computer must be powered on. This is local scheduling; it cannot run when the computer is off.

## Official platform publishing and schedules

Publishing adapters follow the [YouTube resumable upload API](https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol), [TikTok Content Posting API](https://developers.tiktok.com/docs/en/content-posting-api-overview), and [Instagram Reel publishing API](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/content-publishing/). They have not been live-tested against your accounts because this repository has no OAuth credentials or app approvals. The APIs require you to create/configure developer apps and provide short-lived access tokens:

- **YouTube Shorts:** set `YOUTUBE_ACCESS_TOKEN` with the YouTube Data API upload OAuth scope. Upload uses the official resumable `videos.insert` endpoint. This local scheduler submits a public post at the scheduled time; Shorts classification is handled by YouTube from the vertical video format and duration.
- **TikTok:** set `TIKTOK_ACCESS_TOKEN` with the approved `video.publish` scope. Before each post, the adapter queries current creator privacy options, uses TikTok's direct-post and chunked upload endpoints, and checks post status. TikTok requires a registered app and Content Posting API access; unaudited apps may be limited to private posts.
- **Instagram Reels:** set `INSTAGRAM_ACCESS_TOKEN` and `INSTAGRAM_USER_ID` for an eligible Professional account/app. Meta's API fetches the video from a public HTTPS `video_url`, so the same approved output must be hosted at a URL Instagram can fetch. This project does not provide media hosting.

Set secrets in the process environment, never commit them to this repository. Tokens expire and must be refreshed through the platform's OAuth flow; this project does not implement token issuance or refresh. Scheduling is local and requires the computer to be on. YouTube, TikTok, and Instagram API access and app review are controlled by their providers and may change.

After reviewing and explicitly approving a clip, schedule that specific post. The command records your authorization but does not publish immediately:

```powershell
clip-factory-publish schedule outputs\clip.review.json --platform youtube --at "2026-12-20T18:00:00-08:00" --authorize-this-post
```

TikTok example (privacy must be available for your account):

```powershell
clip-factory-publish schedule outputs\clip.review.json --platform tiktok --privacy SELF_ONLY --at "2026-12-20T18:00:00-08:00" --authorize-this-post
```

For Instagram, add `--instagram-media-url https://your-public-host.example/clip.mp4`. Then create a separate Task Scheduler task to run `clip-factory-publish due --jobs state/publish_jobs.json` at least once per minute. The due command submits only previously authorized jobs whose scheduled time has arrived. It rechecks the rights entry, review approval, and video hash immediately before submission. If the computer is off at the requested time, the task runs late after restart; it does not publish while the computer is off.

If an API call fails after submission may have begun, the job becomes `needs_reconciliation`. Check the platform account before taking further action; the system will not retry an ambiguous post and risk publishing a duplicate. Running `clip-factory-publish due` is the only submission path. No post is made during discovery, rendering, clip approval, or schedule creation.

No cloud hosting, cloud scheduling, automatic OAuth setup, token refresh, or guaranteed post delivery is included.
