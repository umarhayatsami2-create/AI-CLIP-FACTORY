import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from clip_factory.engine import (
    ClipConfig, Segment, check_output, process_video, select_moments, write_srt,
)
from clip_factory.rights import RightsError


def test_moment_scoring_respects_count_and_avoids_overlap():
    transcript = [
        Segment(0, 10, "A routine opening."),
        Segment(20, 30, "Wow this amazing result is important."),
        Segment(40, 50, "Another routine section."),
        Segment(60, 70, "The surprising secret is finally revealed."),
    ]
    moments = select_moments(
        transcript, ClipConfig(min_seconds=10, max_seconds=15, padding_seconds=0,
                               clip_count=2, keywords=("wow", "surprising", "secret")),
        80,
    )
    assert len(moments) == 2
    assert moments[0][0] < moments[1][0]


def test_write_srt_clips_and_offsets_cues(tmp_path):
    output = tmp_path / "clip.srt"
    write_srt([Segment(11.2, 13.4, "Hello there")], 10, 20, output)
    assert "00:00:01,200 --> 00:00:03,400" in output.read_text(encoding="utf-8")
    assert "Hello there" in output.read_text(encoding="utf-8")


def test_permission_gate_runs_before_external_tools(tmp_path):
    video = tmp_path / "provided.mp4"
    video.write_bytes(b"not actually a video")
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n"
        "Unknown,direct,https://example.org,permission,proof,edit repost,no,false,,\n",
        encoding="utf-8",
    )
    with patch("clip_factory.engine.shutil.which") as which:
        with pytest.raises(RightsError):
            process_video(video, "Unknown", rights, tmp_path / "out")
        which.assert_not_called()


def test_quality_check_rejects_landscape(tmp_path):
    output = tmp_path / "fake.mp4"
    output.write_bytes(b"data")
    payload = {"streams": [{"codec_type": "video", "width": 1920, "height": 1080}],
               "format": {"duration": "20"}}
    with patch("clip_factory.engine._run", return_value=json.dumps(payload)):
        with pytest.raises(ValueError, match="1080x1920"):
            check_output(output)


def test_quality_check_rejects_missing_audio(tmp_path):
    output = tmp_path / "fake.mp4"
    output.write_bytes(b"data")
    payload = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
               "format": {"duration": "20"}}
    with patch("clip_factory.engine._run", return_value=json.dumps(payload)):
        with pytest.raises(ValueError, match="audio"):
            check_output(output)


def test_process_emits_pending_review_without_publishing(tmp_path):
    video = tmp_path / "authorized.mp4"
    video.write_bytes(b"source")
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n"
        "Creator,direct,https://example.org,permission,proof,edit repost,no,true,,\n",
        encoding="utf-8",
    )
    metadata = {"streams": [{"codec_type": "video", "width": 1920, "height": 1080},
                            {"codec_type": "audio"}], "format": {"duration": "80"}}
    segments = [Segment(10, 25, "Wow an amazing result"), Segment(40, 55, "A surprising discovery")]
    transcriber = type("T", (), {"transcribe": lambda self, path: segments})()
    quality = {"duration_seconds": 15, "width": 1080, "height": 1920,
               "has_audio": True, "size_bytes": 1000}
    with patch("clip_factory.engine.shutil.which", return_value="ffmpeg"),          patch("clip_factory.engine.probe_video", return_value=metadata),          patch("clip_factory.engine.render_clip", side_effect=lambda source, start, end, subtitle, dest, ffmpeg:
               dest.write_bytes(b"video")),          patch("clip_factory.engine.check_output", return_value=quality):
        results = process_video(video, "Creator", rights, tmp_path / "out",
                                transcriber=transcriber,
                                config=ClipConfig(min_seconds=10, max_seconds=20, padding_seconds=0,
                                                  clip_count=1, keywords=("wow",)))
    assert results[0]["status"] == "pending_review"
    assert (tmp_path / "out" / "authorized_clip_01.review.json").is_file()
    assert json.loads((tmp_path / "out" / "authorized_clip_01.review.json").read_text())["status"] == "pending_review"



def test_quality_check_requires_subtitles(tmp_path):
    output = tmp_path / "fake.mp4"
    output.write_bytes(b"data")
    (tmp_path / "fake.srt").write_text("1\\n00:00:00,000 --> 00:00:01,000\\nCaption\\n", encoding="utf-8")
    payload = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920},
                           {"codec_type": "audio"}],
               "format": {"duration": "20"}}
    with patch("clip_factory.engine._run", side_effect=[json.dumps(payload), ""]):
        assert check_output(output)["has_subtitles"] is True


def test_quality_check_rejects_decode_error(tmp_path):
    output = tmp_path / "fake.mp4"
    output.write_bytes(b"data")
    (tmp_path / "fake.srt").write_text("caption", encoding="utf-8")
    payload = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920},
                           {"codec_type": "audio"}],
               "format": {"duration": "20"}}
    with patch("clip_factory.engine._run", side_effect=[json.dumps(payload), RuntimeError("decode failed")]):
        with pytest.raises(RuntimeError, match="decode failed"):
            check_output(output)
