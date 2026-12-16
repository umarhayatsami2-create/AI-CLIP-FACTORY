import csv
from datetime import date

import pytest

from clip_factory.rights import RightsError, authorize_video, authorize_video_file


FIELDS = [
    "source_name", "platform", "channel_url", "permission_type",
    "permission_evidence", "allowed_use", "attribution_required", "approved",
    "notes", "expires_on",
]


def write_register(path, **changes):
    row = {
        "source_name": "Creator A",
        "platform": "direct permission",
        "channel_url": "https://example.org/source",
        "permission_type": "written permission",
        "permission_evidence": "https://example.org/permission",
        "allowed_use": "edit,repost",
        "attribution_required": "yes",
        "approved": "true",
        "notes": "",
        "expires_on": "",
    }
    row.update(changes)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerow(row)


def test_allows_explicit_documented_edit_and_repost(tmp_path):
    register = tmp_path / "rights.csv"
    write_register(register)
    assert authorize_video("Creator A", register).source_name == "Creator A"


@pytest.mark.parametrize("changes", [
    {"approved": "false"},
    {"permission_type": ""},
    {"permission_evidence": ""},
    {"channel_url": ""},
    {"allowed_use": "edit"},
    {"allowed_use": "repost"},
    {"expires_on": "2020-01-01"},
])
def test_rejects_unapproved_or_insufficient_permission(tmp_path, changes):
    register = tmp_path / "rights.csv"
    write_register(register, **changes)
    with pytest.raises(RightsError):
        authorize_video("Creator A", register, today=date(2026, 1, 1))


def test_rejects_unknown_source(tmp_path):
    register = tmp_path / "rights.csv"
    write_register(register)
    with pytest.raises(RightsError):
        authorize_video("Unknown", register)


def test_rejects_ambiguous_source(tmp_path):
    register = tmp_path / "rights.csv"
    write_register(register)
    with register.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writerow({
            "source_name": "Creator A", "platform": "direct",
            "channel_url": "https://example.org/second", "permission_type": "written",
            "permission_evidence": "evidence", "allowed_use": "edit repost",
            "attribution_required": "no", "approved": "true",
            "notes": "", "expires_on": "",
        })
    with pytest.raises(RightsError):
        authorize_video("Creator A", register)


def test_video_file_must_exist(tmp_path):
    register = tmp_path / "rights.csv"
    write_register(register)
    with pytest.raises(RightsError):
        authorize_video_file(tmp_path / "missing.mp4", "Creator A", register)


def test_malformed_register_fails_closed(tmp_path):
    register = tmp_path / "rights.csv"
    register.write_text("source_name,approved\nCreator A,true\n", encoding="utf-8")
    with pytest.raises(RightsError):
        authorize_video("Creator A", register)
