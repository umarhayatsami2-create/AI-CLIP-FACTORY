import csv
import json
import socket
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from clip_factory.internet_archive import (
    ArchiveAPIError, ArchiveCandidate, LICENSE_PATHS, _advanced_search_url,
    _download_official, _request_json, discover_and_queue,
)


def search_result(identifier="sample-item"):
    return {"response": {"docs": [{
        "identifier": identifier,
        "title": "Funny animals entertainment science technology sports education storytelling",
    }]}}


def item_metadata(*, license_url="https://creativecommons.org/licenses/by/4.0/",
                  identifier="sample-item", files=None):
    return {
        "metadata": {
            "identifier": identifier,
            "mediatype": "movies",
            "title": "Science animal story",
            "creator": "Archive Creator",
            "description": "An educational video about animals and science.",
            "licenseurl": license_url,
        },
        "files": files if files is not None else [
            {"name": "sample.mp4", "format": "MPEG4", "size": "4096",
             "private": "false", "access-restricted": "false"},
            {"name": "notes.txt", "format": "Text", "size": "200"},
        ],
    }


def mock_requester(metadata=None, *, search=None, fail=False):
    def request(url, **kwargs):
        parsed = urlparse(url)
        if parsed.path.endswith("/advancedsearch.php"):
            if fail:
                raise ArchiveAPIError("mock network unavailable")
            return search or search_result()
        identifier = unquote(parsed.path.rsplit("/", 1)[-1])
        return (metadata or {}).get(identifier, item_metadata(identifier=identifier))
    return request


def write_rights(path, *, approved="true", license_name="CC BY 4.0",
                 identifier="sample-item"):
    fields = [
        "source_name", "platform", "channel_url", "permission_type",
        "permission_evidence", "allowed_use", "attribution_required",
        "approved", "notes", "expires_on",
    ]
    row = {
        "source_name": f"Internet Archive:{identifier}",
        "platform": "Internet Archive",
        "channel_url": f"https://archive.org/details/{identifier}",
        "permission_type": license_name,
        "permission_evidence": "https://creativecommons.org/licenses/by/4.0/",
        "allowed_use": "edit repost",
        "attribution_required": "true",
        "approved": approved,
        "notes": "Archive Creator",
        "expires_on": "",
    }
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)


def test_valid_license_and_creator_metadata_can_be_queued_only_with_manual_approval(tmp_path):
    rights = tmp_path / "rights.csv"
    write_rights(rights)
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    downloaded = []

    def downloader(candidate, target, **kwargs):
        downloaded.append(candidate.download_url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"v" * candidate.file_size)

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json",
        categories={"science": ("science",)},
        requester=mock_requester(), downloader=downloader,
    )
    assert report["discovered"] == 1
    assert report["eligible"] == 1
    assert report["queued"] == 1
    assert len(downloaded) == 1
    assert report["items"][0]["license"] == "CC BY 4.0"
    queued = list(csv.DictReader(queue.open(encoding="utf-8")))
    assert len(queued) == 1
    assert Path(queued[0]["video_path"]).is_file()


def test_dry_run_previews_valid_item_without_modifying_rights_or_queue(tmp_path):
    rights = tmp_path / "rights.csv"
    write_rights(rights)
    original_rights = rights.read_text(encoding="utf-8")
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    original_queue = queue.read_text(encoding="utf-8")
    calls = []

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"animals": ("animals",)}, requester=mock_requester(),
        downloader=lambda candidate, target, **kwargs: calls.append(target),
    )
    assert report["eligible"] == 1
    assert report["queued"] == 0
    assert report["items"][0]["rights_gate"] == "manually approved"
    assert rights.read_text(encoding="utf-8") == original_rights
    assert queue.read_text(encoding="utf-8") == original_queue
    assert not (tmp_path / "downloads").exists()
    assert not calls


def test_missing_license_is_rejected_and_never_approved_automatically(tmp_path):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n",
        encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json",
        categories={"education": ("education",)},
        requester=mock_requester({"sample-item": item_metadata(license_url="")}),
        downloader=lambda candidate, target, **kwargs: pytest.fail("must not download"),
    )
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "missing_or_incompatible_license"
    assert len(list(csv.DictReader(rights.open(encoding="utf-8")))) == 0


def test_incompatible_noncommercial_license_is_rejected(tmp_path):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n",
        encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", categories={"funny": ("funny",)},
        requester=mock_requester({"sample-item": item_metadata(
            license_url="https://creativecommons.org/licenses/by-nc/4.0/")}),
    )
    assert report["eligible"] == 0
    assert report["rejections"][0]["reason"] == "missing_or_incompatible_license"


def test_missing_manual_rights_approval_blocks_even_publicly_accessible_item(tmp_path):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,attribution_required,approved,notes,expires_on\n",
        encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", categories={"science": ("science",)},
        requester=mock_requester(), dry_run=True,
    )
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "rights_not_approved"
    assert not (tmp_path / "downloads").exists()


def test_duplicate_item_is_not_downloaded_or_queued_twice(tmp_path):
    rights = tmp_path / "rights.csv"
    write_rights(rights)
    queue = tmp_path / "queue.csv"
    queue.write_text(
        "video_path,source_name\nexisting.mp4,Internet Archive:sample-item\n",
        encoding="utf-8",
    )
    calls = []
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", categories={"storytelling": ("story",)},
        requester=mock_requester(), downloader=lambda candidate, target: calls.append(target),
    )
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "already_queued"
    assert not calls
    assert len(list(csv.DictReader(queue.open(encoding="utf-8")))) == 1


def test_request_retries_with_backoff_then_reports_clear_failure():
    attempts = []
    delays = []

    def failing_opener(request, timeout):
        attempts.append((request.full_url, timeout))
        raise urllib.error.URLError("offline")

    with pytest.raises(ArchiveAPIError, match="failed after 3 attempts"):
        _request_json("https://archive.org/advancedsearch.php", retries=3,
                      opener=failing_opener, sleep=delays.append, random_value=lambda: 0)
    assert len(attempts) == 3
    assert delays == [0.5, 1.0]


def test_response_body_timeout_retries_and_is_reported():
    attempts = []
    applied_timeouts = []
    delays = []

    class StalledResponse:
        def __init__(self):
            self.fp = self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, value):
            applied_timeouts.append(value)

        def recv(self, size):
            return b""

        def read1(self, size):
            raise socket.timeout("body stalled")

    def opener(request, timeout):
        attempts.append(request.full_url)
        return StalledResponse()

    with pytest.raises(ArchiveAPIError, match="timeout 4s"):
        _request_json(
            "https://archive.org/metadata/stalled",
            timeout=4, retries=2, opener=opener,
            sleep=delays.append, random_value=lambda: 0,
        )
    assert len(attempts) == 2
    assert len(applied_timeouts) == 2
    assert all(0 < value <= 4 for value in applied_timeouts)
    assert delays == [0.5]


def test_metadata_timeout_skips_item_and_continues_to_next(tmp_path):
    rights = tmp_path / "rights.csv"
    write_rights(rights, identifier="good-item")
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    calls = []

    def requester(url, **kwargs):
        calls.append(url)
        parsed = urlparse(url)
        if parsed.path.endswith("/advancedsearch.php"):
            return {"response": {"docs": [
                {"identifier": "slow-item", "title": "Science animals"},
                {"identifier": "good-item", "title": "Science animals"},
            ]}}
        identifier = unquote(parsed.path.rsplit("/", 1)[-1])
        if identifier == "slow-item":
            raise ArchiveAPIError("response body timed out")
        return item_metadata(identifier="good-item")

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"science": ("science",)}, requester=requester,
    )
    assert report["discovered"] == 2
    assert report["eligible"] == 1
    assert report["errors"] == [{
        "identifier": "slow-item", "error": "response body timed out",
    }]
    assert any("good-item" in url for url in calls)
    assert not (tmp_path / "downloads").exists()



def test_media_response_body_timeout_is_bounded_and_retried(tmp_path):
    import socket

    attempts = []
    applied_timeouts = []
    delays = []
    candidate = ArchiveCandidate(
        identifier="stalled-item", title="Test", creator="Creator",
        description="", source_url="https://archive.org/details/stalled-item",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        license_name="CC BY 4.0", attribution_required=True,
        file_name="clip.mp4", file_format="MPEG4", file_size=4096, score=1.0,
    )

    class StalledResponse:
        def __init__(self):
            self.fp = self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, value):
            applied_timeouts.append(value)

        def recv(self, size):
            return b""

        def read1(self, size):
            raise socket.timeout("media response stalled")

    def opener(request, timeout):
        attempts.append(request.full_url)
        return StalledResponse()

    target = tmp_path / "clip.mp4"
    with pytest.raises(ArchiveAPIError, match="failed after 2 attempts"):
        _download_official(
            candidate, target, timeout=3, retries=2, opener=opener,
            sleep=delays.append,
        )
    assert len(attempts) == 2
    assert len(applied_timeouts) == 2
    assert all(0 < value <= 3 for value in applied_timeouts)
    assert delays == [0.5]
    assert not target.exists()


def test_advanced_search_filters_to_whitelisted_licenses_and_content_fields():
    params = parse_qs(urlparse(_advanced_search_url("wildlife", 7)).query)
    query = params["q"][0]
    assert "mediatype:movies" in query
    for path in LICENSE_PATHS:
        assert f"licenseurl:http*creativecommons.org{path}*" in query
    assert "by-nc" not in query.casefold()
    assert "by-nd" not in query.casefold()
    assert 'title:"wildlife"' in query
    assert 'subject:"wildlife"' in query
    assert 'description:"wildlife"' in query
    assert params["fl[]"].count("subject") == 1
    assert params["rows"] == ["7"]


def test_irrelevant_search_docs_are_skipped_but_all_content_fields_match(tmp_path):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,"
        "attribution_required,approved,notes,expires_on\n", encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    metadata_requests = []

    def requester(url, **kwargs):
        parsed = urlparse(url)
        if parsed.path.endswith("/advancedsearch.php"):
            return {"response": {"docs": [
                {"identifier": "by-title", "title": "Wildlife documentary"},
                {"identifier": "by-subject", "title": "Nature film", "subject": ["Wildlife"]},
                {"identifier": "by-description", "title": "Nature film", "description": "Wildlife story"},
                {"identifier": "irrelevant", "title": "City traffic report"},
            ]}}
        identifier = unquote(parsed.path.rsplit("/", 1)[-1])
        metadata_requests.append(identifier)
        return item_metadata(identifier=identifier)

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"animals": ("wildlife",)}, requester=requester,
    )
    assert metadata_requests == ["by-title", "by-subject", "by-description"]
    assert {item["identifier"] for item in report["items"]} == set(metadata_requests)
    assert report["rejected"] == 4
    assert any(
        row["identifier"] == "irrelevant" and row["reason"] == "irrelevant_search_result"
        for row in report["rejections"]
    )


def test_duplicate_identifiers_across_queries_fetch_metadata_once(tmp_path):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,"
        "attribution_required,approved,notes,expires_on\n", encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    metadata_requests = []
    search_calls = 0

    def requester(url, **kwargs):
        nonlocal search_calls
        parsed = urlparse(url)
        if parsed.path.endswith("/advancedsearch.php"):
            search_calls += 1
            return {"response": {"docs": [
                {"identifier": "repeated", "title": "Wildlife science film"},
            ]}}
        identifier = unquote(parsed.path.rsplit("/", 1)[-1])
        metadata_requests.append(identifier)
        return item_metadata(identifier=identifier)

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"animals": ("wildlife",), "science": ("science",)},
        requester=requester,
    )
    assert search_calls == 2
    assert report["discovered"] == 2
    assert metadata_requests == ["repeated"]
    assert len(report["items"]) == 1


@pytest.mark.parametrize("license_url", [
    "https://creativecommons.org/licenses/by-nc/4.0/",
    "https://creativecommons.org/licenses/by-nd/4.0/",
    "https://example.org/license/open/",
])
def test_metadata_authority_rejects_non_whitelisted_licenses(tmp_path, license_url):
    rights = tmp_path / "rights.csv"
    rights.write_text(
        "source_name,platform,channel_url,permission_type,permission_evidence,allowed_use,"
        "attribution_required,approved,notes,expires_on\n", encoding="utf-8",
    )
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "downloads",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"animals": ("animals",)},
        requester=mock_requester({
            "sample-item": item_metadata(license_url=license_url),
        }),
    )
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "missing_or_incompatible_license"
