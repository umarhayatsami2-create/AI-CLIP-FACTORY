import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request

import pytest

from clip_factory.publishing import (
    PublishError, run_due_jobs, schedule_post, submit_job,
)


def approved_clip(tmp_path):
    rights = tmp_path / "rights.csv"
    fields = ["source_name", "platform", "channel_url", "permission_type",
              "permission_evidence", "allowed_use", "attribution_required",
              "approved", "notes", "expires_on"]
    row = {
        "source_name": "Creator", "platform": "Creator",
        "channel_url": "https://example.test/creator",
        "permission_type": "Written permission",
        "permission_evidence": "https://example.test/permission",
        "allowed_use": "edit repost", "attribution_required": "false",
        "approved": "true", "notes": "", "expires_on": "",
    }
    with rights.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"approved video bytes")
    subtitle = tmp_path / "clip.srt"
    subtitle.write_text("1\\n00:00:00,000 --> 00:00:01,000\\nHello\\n", encoding="utf-8")
    review = tmp_path / "clip.review.json"
    review.write_text(json.dumps({
        "status": "approved", "source_name": "Creator",
        "video_file": video.name, "subtitle_file": subtitle.name,
        "transcript_excerpt": "Hello",
        "quality": {"width": 1080, "height": 1920, "has_audio": True, "has_subtitles": True},
    }), encoding="utf-8")
    return review, rights, video


def test_schedule_requires_human_clip_approval_and_explicit_post_authorization(tmp_path):
    review, rights, _ = approved_clip(tmp_path)
    with pytest.raises(PublishError, match="Explicit per-post"):
        schedule_post(review_path=review, rights_csv=rights, platform="youtube",
                      schedule_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat())
    record = json.loads(review.read_text(encoding="utf-8"))
    record["status"] = "pending_review"
    review.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(PublishError, match="human-approved"):
        schedule_post(review_path=review, rights_csv=rights, platform="youtube",
                      schedule_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),
                      authorized_by_operator=True)


def test_scheduled_job_is_not_submitted_before_due_and_needs_reconciliation_after_failure(tmp_path, monkeypatch):
    review, rights, _ = approved_clip(tmp_path)
    jobs_path = tmp_path / "jobs.json"
    future = datetime.now(timezone.utc)+timedelta(days=1)
    job = schedule_post(review_path=review, rights_csv=rights, platform="youtube",
                        schedule_at=future.isoformat(), jobs_path=jobs_path,
                        authorized_by_operator=True)
    assert job["status"] == "pending"
    assert run_due_jobs(jobs_path=jobs_path, now=datetime.now(timezone.utc))["results"] == []
    monkeypatch.delenv("YOUTUBE_ACCESS_TOKEN", raising=False)
    result = run_due_jobs(jobs_path=jobs_path, now=future+timedelta(seconds=1))
    assert result["results"][0]["status"] == "blocked"
    jobs = json.loads(jobs_path.read_text(encoding="utf-8"))["jobs"]
    assert next(iter(jobs.values()))["status"] == "pending"


def test_publishing_rechecks_rights_and_clip_hash_before_submission(tmp_path, monkeypatch):
    review, rights, video = approved_clip(tmp_path)
    future = datetime.now(timezone.utc)+timedelta(days=1)
    job = schedule_post(review_path=review, rights_csv=rights, platform="youtube",
                        schedule_at=future.isoformat(), authorized_by_operator=True)
    video.write_bytes(b"replaced after approval")
    monkeypatch.setenv("YOUTUBE_ACCESS_TOKEN", "test-only-token")
    with pytest.raises(PublishError, match="changed after scheduling"):
        submit_job(job, opener=lambda request, timeout: pytest.fail("must not call API"))


def test_tiktok_api_flow_uses_creator_privacy_options_and_official_endpoints(tmp_path):
    review, rights, _ = approved_clip(tmp_path)
    future = datetime.now(timezone.utc)+timedelta(days=1)
    job = schedule_post(review_path=review, rights_csv=rights, platform="tiktok",
                        schedule_at=future.isoformat(), authorized_by_operator=True,
                        privacy_level="SELF_ONLY")
    import os
    previous = os.environ.get("TIKTOK_ACCESS_TOKEN")
    os.environ["TIKTOK_ACCESS_TOKEN"] = "test-only-token"
    calls = []

    class Response:
        def __init__(self, payload=None, status=200, headers=None):
            self.payload, self.status, self.headers = payload or {}, status, headers or {}
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.payload).encode()

    def opener(request, timeout):
        url = request.full_url
        calls.append((url, request.get_method()))
        if url.endswith("creator_info/query/"):
            return Response({"data": {"privacy_level_options": ["SELF_ONLY"]}})
        if url.endswith("video/init/"):
            return Response({"data": {"publish_id": "publish-1",
                                       "upload_url": "https://open-upload.tiktokapis.com/video/upload"}})
        if "open-upload.tiktokapis.com" in url:
            return Response(status=200)
        if url.endswith("status/fetch/"):
            return Response({"data": {"status": "PUBLISH_COMPLETE"}})
        raise AssertionError(url)

    try:
        response = submit_job(job, opener=opener)
        assert response["publish_id"] == "publish-1"
        assert [method for _, method in calls] == ["POST", "POST", "PUT", "POST"]
        assert all("open.tiktokapis.com" in url for url, _ in calls if "tiktokapis.com" in url)
    finally:
        if previous is None: os.environ.pop("TIKTOK_ACCESS_TOKEN", None)
        else: os.environ["TIKTOK_ACCESS_TOKEN"] = previous


def test_instagram_schedule_requires_https_media_url(tmp_path):
    review, rights, _ = approved_clip(tmp_path)
    future = datetime.now(timezone.utc)+timedelta(days=1)
    with pytest.raises(ValueError, match="public HTTPS media URL"):
        schedule_post(review_path=review, rights_csv=rights, platform="instagram",
                      schedule_at=future.isoformat(), authorized_by_operator=True,
                      instagram_media_url="C:/local/clip.mp4")


def test_review_files_cannot_escape_output_folder(tmp_path):
    review, rights, _ = approved_clip(tmp_path)
    outside = tmp_path.parent / "outside.mp4"
    outside.write_bytes(b"not an approved output")
    record = json.loads(review.read_text(encoding="utf-8"))
    record["video_file"] = "../outside.mp4"
    review.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(PublishError, match="must stay inside the output folder"):
        schedule_post(review_path=review, rights_csv=rights, platform="youtube",
                      schedule_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),
                      authorized_by_operator=True)


def test_interrupted_submission_is_reported_for_reconciliation(tmp_path):
    jobs_path = tmp_path / "jobs.json"
    job = {
        "job_id": "interrupted", "status": "submitting",
        "scheduled_at": datetime.now(timezone.utc).isoformat(),
    }
    jobs_path.write_text(json.dumps({"jobs": {"interrupted": job}}), encoding="utf-8")
    report = run_due_jobs(jobs_path=jobs_path)
    assert report["results"] == [{
        "job_id": "interrupted", "status": "needs_reconciliation",
        "error": "Previous run ended during submission; inspect the platform before retrying.",
    }]
