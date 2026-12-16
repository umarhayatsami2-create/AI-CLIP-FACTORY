import csv
import json
from datetime import date
from pathlib import Path

import pytest

from clip_factory.daily import approve_review, run_daily


def rights_file(path):
    path.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n"
        "Creator,direct,https://example.org,permission,proof,edit repost,no,true,,\n",
        encoding="utf-8",
    )


def test_daily_runner_skips_unapproved_and_caps_at_three(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights)
    video_a, video_b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    video_a.write_bytes(b"a")
    video_b.write_bytes(b"b")
    manifest = tmp_path / "queue.csv"
    manifest.write_text(
        f"video_path,source_name\n{video_a},Creator\n{video_b},Unknown\n",
        encoding="utf-8",
    )

    def processor(video, source, rights_csv, out, config):
        return [
            {"start_seconds": i * 10, "end_seconds": (i + 1) * 10,
             "video_file": f"v{i}.mp4", "status": "pending_review"}
            for i in range(config.clip_count)
        ]

    report = run_daily(manifest, rights, tmp_path / "out", tmp_path / "state.json",
                       run_date=date(2026, 1, 1), processor=processor)
    assert report["created"] == 3
    assert report["pending_review"] == 3
    assert report["rejected"] == 1


def test_daily_resume_does_not_duplicate_same_input(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights)
    video = tmp_path / "a.mp4"
    video.write_bytes(b"a")
    manifest = tmp_path / "queue.csv"
    manifest.write_text(f"video_path,source_name\n{video},Creator\n", encoding="utf-8")
    calls = []

    def processor(video, source, rights_csv, out, config):
        calls.append(1)
        return [{"start_seconds": 0, "end_seconds": 10, "video_file": "v.mp4"}]

    args = (manifest, rights, tmp_path / "out", tmp_path / "state.json")
    first = run_daily(*args, run_date=date(2026, 1, 1), processor=processor)
    second = run_daily(*args, run_date=date(2026, 1, 1), processor=processor)
    assert first["created"] == 1
    assert second["created"] == 0
    assert len(calls) == 1


def test_approval_limit_is_three(tmp_path):
    state = tmp_path / "state.json"
    state.write_text('{"days": {}}', encoding="utf-8")
    files = []
    for i in range(4):
        path = tmp_path / f"{i}.review.json"
        path.write_text(json.dumps({"status": "pending_review"}), encoding="utf-8")
        files.append(path)
    for path in files[:3]:
        approve_review(path, state, run_date=date(2026, 1, 1))
    with pytest.raises(ValueError, match="limit"):
        approve_review(files[3], state, run_date=date(2026, 1, 1))


def test_daily_report_persisted(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights)
    manifest = tmp_path / "queue.csv"
    manifest.write_text("video_path,source_name\n", encoding="utf-8")
    report = run_daily(manifest, rights, tmp_path / "out", tmp_path / "state.json",
                       run_date=date(2026, 1, 2))
    saved = json.loads((tmp_path / "out" / "daily-report-2026-01-02.json").read_text())
    assert saved == report
