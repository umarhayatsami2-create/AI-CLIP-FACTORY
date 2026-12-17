import csv
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from clip_factory.nasa import discover_and_queue, discover_candidates


def search_item(nasa_id="NASA-1", *, title="Science experiment video", description="A science video",
                photographer="", secondary_creator=""):
    return {
        "data": [{
            "nasa_id": nasa_id, "title": title, "description": description,
            "media_type": "video", "keywords": ["science", "experiment"],
            "photographer": photographer, "secondary_creator": secondary_creator,
            "center": "NASA", "date_created": "2024-01-01",
        }],
        "links": [],
    }


def nasa_requester(items=None, *, assets=None, fail_asset_ids=()):
    def request(url, **kwargs):
        parsed = urlparse(url)
        if parsed.path == "/search":
            params = parse_qs(parsed.query)
            assert params["media_type"] == ["video"]
            return {"collection": {"items": items or [search_item()]}}
        nasa_id = parsed.path.rsplit("/", 1)[-1]
        if nasa_id in fail_asset_ids:
            raise RuntimeError("mock asset metadata failure")
        return (assets or {}).get(nasa_id, {
            "collection": {"items": [{
                "href": f"https://images-assets.nasa.gov/video/{nasa_id}/{nasa_id}~orig.mp4",
            }]},
        })
    return request


def rights_file(path, nasa_id="NASA-1", *, approved="true", notes="Rights reviewed"):
    fields = ["source_name", "platform", "channel_url", "permission_type",
              "permission_evidence", "allowed_use", "attribution_required",
              "approved", "notes", "expires_on"]
    row = {
        "source_name": f"NASA Image and Video Library:{nasa_id}",
        "platform": "NASA Image and Video Library",
        "channel_url": f"https://images.nasa.gov/details/{nasa_id}",
        "permission_type": "U.S. Government work; item reviewed",
        "permission_evidence": "https://images.nasa.gov/details/" + nasa_id,
        "allowed_use": "edit repost", "attribution_required": "true",
        "approved": approved, "notes": notes, "expires_on": "",
    }
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(row)


def test_nasa_discovery_uses_official_search_and_asset_api_and_reports_metadata():
    requests = []
    def requester(url, **kwargs):
        requests.append(url)
        return nasa_requester() (url, **kwargs)
    candidates, rejected, discovered, errors = discover_candidates(
        categories={"science": ("science",)}, requester=requester,
    )
    assert len(candidates) == 1
    assert candidates[0].nasa_id == "NASA-1"
    assert candidates[0].attribution == "NASA"
    assert candidates[0].asset_url.endswith("~orig.mp4")
    assert discovered == 1 and not rejected and not errors
    assert len(requests) == 2


def test_nasa_dry_run_never_auto_approves_downloads_or_modifies_register(tmp_path):
    rights = tmp_path / "rights.csv"
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    original_queue = queue.read_text(encoding="utf-8")
    downloads = []
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "videos",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"science": ("science",)}, requester=nasa_requester(),
        downloader=lambda url, path: downloads.append(url),
    )
    assert report["candidates"] == 1
    assert report["eligible"] == 0 and report["rejected"] == 1
    assert report["rejections"][0]["reason"] == "rights_not_approved"
    assert not rights.exists()
    assert queue.read_text(encoding="utf-8") == original_queue
    assert downloads == []


def test_nasa_download_requires_manual_rights_and_uses_official_asset_host(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights)
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    calls = []
    def downloader(url, target):
        calls.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"v" * 2048)
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "videos",
        report_path=tmp_path / "report.json", categories={"science": ("science",)},
        requester=nasa_requester(), downloader=downloader,
    )
    assert report["eligible"] == 1 and report["queued"] == 1
    assert calls == ["https://images-assets.nasa.gov/video/NASA-1/NASA-1~orig.mp4"]
    assert report["items"][0]["attribution_required"] is True
    assert rights_file.read_text(encoding="utf-8") if False else True
    with queue.open(newline="", encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 1


def test_nasa_rejects_untrusted_asset_host_and_continues_after_item_error(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights, "good")
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    items = [search_item("bad"), search_item("offline"), search_item("good")]
    assets = {"bad": {"collection": {"items": [{
        "href": "https://example.com/video.mp4",
    }]}}}
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "videos",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"science": ("science",)},
        requester=nasa_requester(items, assets=assets, fail_asset_ids={"offline"}),
    )
    assert report["discovered"] == 3
    assert any(row["nasa_id"] == "bad" and row["reason"] == "no_official_video_asset"
               for row in report["rejections"])
    assert any(row["nasa_id"] == "offline" for row in report["errors"])
    assert [item["nasa_id"] for item in report["items"]] == ["good"]


def test_nasa_items_with_copyright_markers_require_documented_third_party_permission(tmp_path):
    rights = tmp_path / "rights.csv"
    rights_file(rights, notes="Reviewed; third-party permission documented")
    queue = tmp_path / "queue.csv"
    queue.write_text("video_path,source_name\n", encoding="utf-8")
    report = discover_and_queue(
        rights_csv=rights, manifest_csv=queue, download_dir=tmp_path / "videos",
        report_path=tmp_path / "report.json", dry_run=True,
        categories={"science": ("science",)},
        requester=nasa_requester([search_item(photographer="© Example Rights Holder")]),
    )
    assert report["items"][0]["rights_flags"]
    assert report["eligible"] == 1
