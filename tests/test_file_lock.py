import json
import os

import pytest

from clip_factory.file_lock import LockBusy, acquire_process_lock, release_process_lock


def test_process_lock_blocks_concurrent_owner_and_releases(tmp_path):
    path = tmp_path / "run.lock"
    fd, recovered = acquire_process_lock(path)
    assert recovered is False
    with pytest.raises(LockBusy):
        acquire_process_lock(path)
    release_process_lock(path, fd)
    assert not path.exists()


def test_process_lock_reclaims_a_dead_owner(tmp_path):
    path = tmp_path / "run.lock"
    path.write_text(json.dumps({"pid": 99999999, "created_at": 0}), encoding="utf-8")
    fd, recovered = acquire_process_lock(path)
    try:
        assert recovered is True
        assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    finally:
        release_process_lock(path, fd)
