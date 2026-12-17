"""Explicitly authorized publishing through documented platform APIs.

Jobs require an approved review sidecar, a fresh rights check, and an
operator-created schedule entry. Ambiguous submissions are never retried.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .file_lock import LockBusy, acquire_process_lock, release_process_lock
from .rights import authorize_video_file

YOUTUBE_UPLOAD = "https://youtube.googleapis.com/upload/youtube/v3/videos"
TIKTOK_CREATOR_INFO = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
TIKTOK_INIT = "https://open.tiktokapis.com/v2/post/publish/video/init/"
TIKTOK_STATUS = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
DEFAULT_JOBS = Path("state/publish_jobs.json")


class PublishError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Schedule timestamps must include a timezone (ISO-8601).")
    return parsed.astimezone(timezone.utc)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _review_context(review_path: str | Path, rights_csv: str | Path) -> dict:
    review_file = Path(review_path).resolve()
    try:
        review = json.loads(review_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"Cannot read review record: {exc}") from exc
    if not isinstance(review, dict):
        raise PublishError("Review record must contain a JSON object.")
    if review.get("status") != "approved":
        raise PublishError("Only a human-approved review record can be scheduled.")
    source = str(review.get("source_name", "")).strip()
    video_name = review.get("video_file")
    if not source or not video_name:
        raise PublishError("Review record is missing its source or output video.")

    def output_path(name: object, label: str) -> Path:
        if not isinstance(name, str) or not name.strip():
            raise PublishError(f"Review record is missing its {label} file.")
        resolved = (review_file.parent / name).resolve()
        try:
            resolved.relative_to(review_file.parent)
        except ValueError as exc:
            raise PublishError(f"Review {label} file must stay inside the output folder.") from exc
        return resolved

    video = output_path(video_name, "video")
    if not video.is_file() or video.stat().st_size <= 0:
        raise PublishError("Approved video file is missing or empty.")
    permission = authorize_video_file(video, source, rights_csv)
    quality = review.get("quality") or {}
    if (quality.get("width"), quality.get("height")) != (1080, 1920):
        raise PublishError("Approved review record does not confirm 1080x1920 output.")
    if quality.get("has_audio") is not True or quality.get("has_subtitles") is not True:
        raise PublishError("Approved review record does not confirm audio and subtitles.")
    subtitle = output_path(review.get("subtitle_file"), "subtitle")
    if not subtitle.is_file():
        raise PublishError("Subtitle sidecar is missing.")
    caption = str(review.get("transcript_excerpt", "")).strip()
    if permission.attribution_required.strip().casefold() in {"true", "yes", "1"}:
        attribution = permission.notes.strip() or permission.channel_url
        if attribution.casefold() not in caption.casefold():
            caption = (caption + "\n\n" + f"Source: {attribution} — {permission.channel_url}").strip()
    title = str(review.get("title", "")).strip() or Path(video_name).stem
    return {"review": review, "review_path": str(review_file), "video": video,
            "source": source, "caption": caption, "title": title,
            "sha256": _hash(video)}


def _load_jobs(path: Path) -> dict:
    if not path.exists():
        return {"jobs": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("jobs"), dict):
            raise ValueError("Invalid jobs structure.")
        return data
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise PublishError(f"Cannot safely read scheduled publish jobs: {exc}") from exc


def _save_jobs(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def schedule_post(*, review_path: str | Path, rights_csv: str | Path, platform: str,
                  schedule_at: str, jobs_path: str | Path = DEFAULT_JOBS,
                  authorized_by_operator: bool = False, caption: str | None = None,
                  title: str | None = None, privacy_level: str = "PUBLIC_TO_EVERYONE",
                  instagram_media_url: str | None = None) -> dict:
    if not authorized_by_operator:
        raise PublishError("Explicit per-post operator authorization is required to schedule.")
    platform = platform.casefold()
    if platform not in {"youtube", "tiktok", "instagram"}:
        raise ValueError("Platform must be youtube, tiktok, or instagram.")
    scheduled = _parse_time(schedule_at)
    if scheduled <= _utcnow():
        raise ValueError("Scheduled time must be in the future.")
    context = _review_context(review_path, rights_csv)
    if caption is not None:
        context["caption"] = caption.strip()
    if title is not None:
        context["title"] = title.strip()
    if not context["caption"]:
        raise ValueError("Caption cannot be empty.")
    if platform == "tiktok" and privacy_level not in {
            "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"}:
        raise ValueError("Unsupported TikTok privacy level.")
    if platform == "instagram":
        parsed = urllib.parse.urlparse(instagram_media_url or "")
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Instagram requires a public HTTPS media URL; local file paths are not accepted.")
    identity = "|".join((context["review_path"], platform, scheduled.isoformat()))
    job_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
    path = Path(jobs_path)
    jobs = _load_jobs(path)
    if job_id in jobs["jobs"]:
        raise PublishError("This approved clip already has a scheduled job.")
    job = {
        "job_id": job_id, "status": "pending", "platform": platform,
        "scheduled_at": scheduled.isoformat(), "review_path": context["review_path"],
        "rights_csv": str(Path(rights_csv).resolve()), "video_sha256": context["sha256"],
        "title": context["title"], "caption": context["caption"],
        "privacy_level": privacy_level, "instagram_media_url": instagram_media_url,
        "authorized_by_operator": True, "authorized_at": _utcnow().isoformat(),
    }
    jobs["jobs"][job_id] = job
    _save_jobs(path, jobs)
    return job


def _api_json(url: str, *, method: str = "POST", token: str, body: dict | None = None,
              opener: Callable = urllib.request.urlopen) -> dict:
    payload = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
    request = urllib.request.Request(url, data=payload, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with opener(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"Official platform API request failed: {exc}") from exc


def _youtube_upload(context: dict, token: str, title: str, caption: str,
                    opener: Callable = urllib.request.urlopen) -> dict:
    video = context["video"]
    size = video.stat().st_size
    metadata = {"snippet": {"title": title[:100], "description": caption, "categoryId": "22"},
                "status": {"privacyStatus": "public"}}
    request = urllib.request.Request(
        YOUTUBE_UPLOAD + "?uploadType=resumable&part=snippet,status",
        data=json.dumps(metadata).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
    )
    with opener(request, timeout=30) as response:
        location = response.headers.get("Location")
    if not location:
        raise PublishError("YouTube did not return a resumable upload URL.")
    parsed = urllib.parse.urlparse(location)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PublishError("YouTube returned an invalid upload URL.")
    connection = http.client.HTTPSConnection(parsed.hostname, timeout=60)
    try:
        connection.putrequest("PUT", parsed.path + ("?" + parsed.query if parsed.query else ""))
        connection.putheader("Content-Type", "video/mp4")
        connection.putheader("Content-Length", str(size))
        connection.endheaders()
        with video.open("rb") as stream:
            while chunk := stream.read(8 * 1024 * 1024):
                connection.send(chunk)
        response = connection.getresponse()
        data = response.read()
        if response.status not in {200, 201}:
            raise PublishError(f"YouTube upload failed with HTTP {response.status}: {data[:500]!r}")
        return json.loads(data.decode("utf-8"))
    finally:
        connection.close()


def _tiktok_publish(context: dict, token: str, title: str, caption: str,
                    privacy: str, opener: Callable = urllib.request.urlopen) -> dict:
    creator = _api_json(TIKTOK_CREATOR_INFO, token=token, body={}, opener=opener)
    creator_data = creator.get("data") or {}
    options = creator_data.get("privacy_level_options") or []
    if privacy not in options:
        raise PublishError("Chosen TikTok privacy level is not currently allowed for this creator.")
    duration = float((context["review"].get("quality") or {}).get("duration_seconds", 0))
    creator_limit = float(creator_data.get("max_video_post_duration_sec", 0))
    if duration <= 0 or (creator_limit and duration > creator_limit):
        raise PublishError("Clip duration exceeds the current TikTok creator limit.")
    video = context["video"]
    size = video.stat().st_size
    chunk_size = min(size, 10 * 1024 * 1024)
    chunks = math.ceil(size / chunk_size)
    init = _api_json(TIKTOK_INIT, token=token, body={
        "post_info": {"title": (caption or title)[:2200], "privacy_level": privacy,
                      "disable_duet": True, "disable_comment": False, "disable_stitch": True},
        "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                        "chunk_size": chunk_size, "total_chunk_count": chunks},
    }, opener=opener)
    data = init.get("data") or {}
    upload_url = data.get("upload_url")
    upload_host = urllib.parse.urlparse(upload_url or "")
    if upload_host.scheme != "https" or upload_host.hostname != "open-upload.tiktokapis.com":
        raise PublishError("TikTok returned an upload URL outside its official upload host.")
    publish_id = data.get("publish_id")
    if not upload_url or not publish_id:
        raise PublishError("TikTok did not return upload and publish identifiers.")
    with video.open("rb") as stream:
        for index in range(chunks):
            chunk = stream.read(chunk_size)
            start = index * chunk_size
            end = start + len(chunk) - 1
            request = urllib.request.Request(upload_url, data=chunk, method="PUT", headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {start}-{end}/{size}",
            })
            with opener(request, timeout=60) as response:
                if response.status not in {200, 201, 206}:
                    raise PublishError(f"TikTok media transfer failed with HTTP {response.status}.")
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        status = _api_json(TIKTOK_STATUS, token=token, body={"publish_id": publish_id}, opener=opener)
        state = (status.get("data") or {}).get("status")
        if state == "PUBLISH_COMPLETE":
            return {"publish_id": publish_id, "status": status}
        if state == "FAILED":
            raise PublishError(f"TikTok post processing failed: {status}")
        time.sleep(5)
    raise PublishError("TikTok did not report a terminal status within 15 minutes.")


def _instagram_publish(context: dict, token: str, user_id: str, media_url: str,
                       caption: str, opener: Callable = urllib.request.urlopen) -> dict:
    version = os.environ.get("META_GRAPH_VERSION", "v27.0")
    root = f"https://graph.instagram.com/{version}/{urllib.parse.quote(user_id, safe='')}"
    create_url = root + "/media?" + urllib.parse.urlencode({
        "media_type": "REELS", "video_url": media_url, "caption": caption,
    })
    created = _api_json(create_url, token=token, body={}, opener=opener)
    container = created.get("id")
    if not container:
        raise PublishError("Instagram did not return a Reel container ID.")
    status_url = root + "/" + urllib.parse.quote(container, safe="") + "?fields=status_code"
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        state = _api_json(status_url, token=token, method="GET", opener=opener)
        status = state.get("status_code")
        if status == "FINISHED":
            break
        if status in {"ERROR", "EXPIRED"}:
            raise PublishError(f"Instagram Reel processing ended with {status}.")
        time.sleep(5)
    else:
        raise PublishError("Instagram Reel processing did not finish within 15 minutes.")
    publish_url = root + "/media_publish?" + urllib.parse.urlencode({
        "creation_id": container,
    })
    return _api_json(publish_url, token=token, body={}, opener=opener)


def submit_job(job: dict, *, opener: Callable = urllib.request.urlopen) -> dict:
    if job.get("authorized_by_operator") is not True:
        raise PublishError("Publish job lacks explicit operator authorization.")
    context = _review_context(job["review_path"], job["rights_csv"])
    if context["sha256"] != job.get("video_sha256"):
        raise PublishError("Approved clip changed after scheduling; create a fresh review and schedule.")
    platform = job["platform"]
    if platform == "youtube":
        token = os.environ.get("YOUTUBE_ACCESS_TOKEN", "")
        if not token:
            raise PublishError("Set YOUTUBE_ACCESS_TOKEN with a YouTube upload OAuth scope.")
        return _youtube_upload(context, token, job["title"], job["caption"], opener)
    if platform == "tiktok":
        token = os.environ.get("TIKTOK_ACCESS_TOKEN", "")
        if not token:
            raise PublishError("Set TIKTOK_ACCESS_TOKEN with an approved video.publish scope.")
        return _tiktok_publish(context, token, job["title"], job["caption"],
                               job["privacy_level"], opener)
    if platform == "instagram":
        token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "")
        user_id = os.environ.get("INSTAGRAM_USER_ID", "")
        if not token or not user_id:
            raise PublishError("Set INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID for a Professional account.")
        return _instagram_publish(context, token, user_id,
                                  job["instagram_media_url"], job["caption"], opener)
    raise PublishError(f"Unknown platform: {platform}")


def _preflight_job(job: dict) -> None:
    context = _review_context(job["review_path"], job["rights_csv"])
    if context["sha256"] != job.get("video_sha256"):
        raise PublishError("Approved clip changed after scheduling.")
    required = {
        "youtube": ("YOUTUBE_ACCESS_TOKEN",),
        "tiktok": ("TIKTOK_ACCESS_TOKEN",),
        "instagram": ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID"),
    }.get(job.get("platform"), ())
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise PublishError("Missing publishing credentials: " + ", ".join(missing))
    if job.get("platform") == "instagram":
        media_url = urllib.parse.urlparse(job.get("instagram_media_url") or "")
        if media_url.scheme != "https" or not media_url.hostname:
            raise PublishError("Instagram requires a public HTTPS media URL.")


def run_due_jobs(*, jobs_path: str | Path = DEFAULT_JOBS,
                 now: datetime | None = None, opener: Callable = urllib.request.urlopen) -> dict:
    path = Path(jobs_path)
    lock_path = path.with_suffix(path.suffix + ".lock")
    try:
        lock_fd, _ = acquire_process_lock(lock_path)
    except LockBusy as exc:
        return {"checked_at": _utcnow().isoformat(), "results": [], "errors": [str(exc)]}
    try:
        data = _load_jobs(path)
        current = (now or _utcnow()).astimezone(timezone.utc)
        results = []
        for job in data["jobs"].values():
            if job.get("status") == "submitting":
                job["status"] = "needs_reconciliation"
                job["error"] = "Previous run ended during submission; inspect the platform before retrying."
                _save_jobs(path, data)
                results.append({"job_id": job["job_id"], "status": job["status"],
                                "error": job["error"]})
                continue
            if job.get("status") != "pending" or _parse_time(job["scheduled_at"]) > current:
                continue
            try:
                _preflight_job(job)
            except Exception as exc:
                results.append({"job_id": job["job_id"], "status": "blocked",
                                "error": f"{type(exc).__name__}: {exc}"})
                continue
            job["status"] = "submitting"
            job["submission_started_at"] = current.isoformat()
            _save_jobs(path, data)
            try:
                response = submit_job(job, opener=opener)
                job["status"] = "submitted"
                job["platform_response"] = response
            except Exception as exc:
                job["status"] = "needs_reconciliation"
                job["error"] = f"{type(exc).__name__}: {exc}"
            job["finished_at"] = _utcnow().isoformat()
            _save_jobs(path, data)
            results.append({"job_id": job["job_id"], "status": job["status"],
                            "error": job.get("error")})
        return {"checked_at": current.isoformat(), "results": results}
    finally:
        release_process_lock(lock_path, lock_fd)
