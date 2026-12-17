from datetime import date

from clip_factory import pipeline


def test_dry_run_calls_all_connectors_without_running_daily(tmp_path, monkeypatch):
    calls = []
    def fake(name):
        def run(**kwargs):
            calls.append(name)
            return {"source": name, "errors": [], "queued": 0}
        return run
    monkeypatch.setattr(pipeline, "discover_commons", fake("commons"))
    monkeypatch.setattr(pipeline, "discover_archive", fake("internet_archive"))
    monkeypatch.setattr(pipeline, "discover_nasa", fake("nasa"))
    monkeypatch.setattr(pipeline, "run_daily", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    result = pipeline.run_pipeline(
        rights_csv=tmp_path / "rights.csv", manifest_csv=tmp_path / "queue.csv",
        download_dir=tmp_path / "downloads", output_dir=tmp_path / "outputs",
        state_path=tmp_path / "state.json", report_dir=tmp_path / "reports",
        dry_run=True,
    )
    assert calls == ["commons", "internet_archive", "nasa"]
    assert result["daily"] is None
    assert result["dry_run"] is True


def test_pipeline_processes_daily_queue_once_after_discovery(tmp_path, monkeypatch):
    calls = []
    def fake(name):
        def run(**kwargs):
            calls.append(name)
            return {"source": name, "errors": [], "queued": 1}
        return run
    monkeypatch.setattr(pipeline, "discover_commons", fake("commons"))
    monkeypatch.setattr(pipeline, "discover_archive", fake("internet_archive"))
    monkeypatch.setattr(pipeline, "discover_nasa", fake("nasa"))
    def run_daily(*args, **kwargs):
        calls.append("daily")
        return {"created": 3, "pending_review": 3, "errors": []}
    monkeypatch.setattr(pipeline, "run_daily", run_daily)
    result = pipeline.run_pipeline(
        rights_csv=tmp_path / "rights.csv", manifest_csv=tmp_path / "queue.csv",
        download_dir=tmp_path / "downloads", output_dir=tmp_path / "outputs",
        state_path=tmp_path / "state.json", report_dir=tmp_path / "reports",
    )
    assert calls == ["commons", "internet_archive", "nasa", "daily"]
    assert result["daily"]["created"] == 3
