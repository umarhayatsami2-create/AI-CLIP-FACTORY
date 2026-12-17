import csv
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from clip_factory.discovery import discover_and_queue, discover_candidates


def meta(value):
    return {"value": value}


def page(*, license_name="CC BY 4.0", artist="<a>Ada Creator</a>", mime="video/webm",
         page_id=321, title="File:Funny science demonstration.webm"):
    return {
        "pageid": page_id,
        "title": title,
        "imageinfo": [{
            "url": "https://upload.wikimedia.org/commons/8/8a/sample.webm",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}",
            "mime": mime,
            "width": 1280,
            "height": 720,
            "extmetadata": {
                "LicenseShortName": meta(license_name),
                "LicenseUrl": meta("https://creativecommons.org/licenses/by/4.0/"),
                "UsageTerms": meta(license_name),
                "AttributionRequired": meta("true"),
                "Artist": meta(artist),
                "Credit": meta(""),
                "Attribution": meta(""),
                "ImageDescription": meta("An educational science demonstration."),
            },
        }],
    }


def requester_with(pages):
    def requester(url):
        params = parse_qs(urlparse(url).query)
        assert params["action"] == ["query"]
        assert params["generator"] == ["search"]
        assert params["gsrnamespace"] == ["6"]
        assert "filetype:video" in params["gsrsearch"][0]
        return {"query": {"pages": pages}}
    return requester


def test_search_uses_commons_official_api_and_categorized_terms():
    pages = [page()]
    candidates, rejected, discovered = discover_candidates(
        categories={"science": ("science demo",)},
        requester=requester_with(pages),
    )
    assert discovered == 1
    assert not rejected
    assert candidates[0].license_name == "CC BY 4.0"
    assert candidates[0].creator == "Ada Creator"
    assert candidates[0].attribution_required is True
    assert candidates[0].source_url.startswith("https://commons.wikimedia.org/")


def test_rejects_non_video_unknown_license_and_missing_attribution():
    candidates, rejected, discovered = discover_candidates(
        categories={"animals": ("animals",)},
        requester=requester_with([
            page(mime="image/jpeg", page_id=1),
            page(license_name="Unknown license", page_id=2),
            page(artist="", page_id=3),
        ]),
    )
    assert discovered == 3
    assert candidates == []
    assert {item["reason"] for item in rejected} == {
        "not_video", "unverified_or_restricted_license", "missing_required_attribution",
    }


def test_dry_run_reports_eligible_without_writing_or_downloading(tmp_path):
    rights = tmp_path / "rights.csv"
    manifest = tmp_path / "queue.csv"
    report_file = tmp_path / "report.json"
    manifest.write_text("video_path,source_name\n", encoding="utf-8")
    called = []

    report = discover_and_queue(
        rights_csv=rights, manifest_csv=manifest, download_dir=tmp_path / "videos",
        report_path=report_file, dry_run=True, categories={"funny": ("funny",)},
        requester=requester_with([page()]),
        downloader=lambda url, target: called.append(target),
    )
    assert report["discovered"] == 1
    assert report["candidates"] == 1
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["queued"] == 0
    assert report["items"][0]["rights_gate"] == "Add and manually approve this item in the rights register first."
    assert report["dry_run"] is True
    assert not rights.exists()
    assert not (tmp_path / "videos").exists()
    assert called == []
    assert json.loads(report_file.read_text(encoding="utf-8")) == report


def test_eligible_download_requires_existing_manual_rights_approval(tmp_path):
    rights = tmp_path / "rights.csv"
    fields = ["source_name", "platform", "channel_url", "permission_type",
              "permission_evidence", "allowed_use", "attribution_required",
              "approved", "notes", "expires_on"]
    source_url = "https://commons.wikimedia.org/wiki/File:Funny_science_demonstration.webm"
    row = {
        "source_name": "Wikimedia Commons:321", "platform": "Wikimedia Commons",
        "channel_url": source_url, "permission_type": "CC BY 4.0",
        "permission_evidence": "https://creativecommons.org/licenses/by/4.0/",
        "allowed_use": "edit repost", "attribution_required": "true",
        "approved": "true", "notes": "Ada Creator", "expires_on": "",
    }
    with rights.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)
    original_rights = rights.read_text(encoding="utf-8")
    manifest = tmp_path / "queue.csv"
    manifest.write_text("video_path,source_name\n", encoding="utf-8")
    report_path = tmp_path / "report.json"
    downloads = []

    def downloader(url, target):
        downloads.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * 2048)

    kwargs = dict(
        rights_csv=rights, manifest_csv=manifest, download_dir=tmp_path / "videos",
        report_path=report_path, categories={"science": ("science demo",)},
        requester=requester_with([page()]), downloader=downloader,
    )
    report = discover_and_queue(**kwargs)
    assert report["candidates"] == 1
    assert report["eligible"] == 1
    assert report["queued"] == 1
    assert len(downloads) == 1
    assert rights.read_text(encoding="utf-8") == original_rights
    with manifest.open(newline="", encoding="utf-8") as handle:
        queued = list(csv.DictReader(handle))
    assert len(queued) == 1
    assert Path(queued[0]["video_path"]).is_file()

    second = discover_and_queue(**kwargs)
    assert second["queued"] == 0
    assert second["rejected"] == 1
    assert len(downloads) == 1


def test_commons_never_auto_approves_or_downloads_unregistered_source(tmp_path):
    rights = tmp_path / "rights.csv"
    manifest = tmp_path / "queue.csv"
    manifest.write_text("video_path,source_name\n", encoding="utf-8")
    original_manifest = manifest.read_text(encoding="utf-8")
    downloads = []
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=manifest, download_dir=tmp_path / "videos",
        report_path=tmp_path / "report.json", categories={"science": ("science",)},
        requester=requester_with([page()]),
        downloader=lambda url, target: downloads.append(url),
    )
    assert report["eligible"] == 0
    assert report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "rights_not_approved"
    assert not rights.exists()
    assert manifest.read_text(encoding="utf-8") == original_manifest
    assert not (tmp_path / "videos").exists()
    assert downloads == []

def test_rejects_license_name_with_unrelated_evidence_url():
    invalid = page()
    invalid["imageinfo"][0]["extmetadata"]["LicenseUrl"] = meta("https://example.org/license")
    candidates, rejected, _ = discover_candidates(
        categories={"science": ("science",)},
        requester=requester_with([invalid]),
    )
    assert candidates == []
    assert rejected[0]["reason"] == "unverified_or_restricted_license"
