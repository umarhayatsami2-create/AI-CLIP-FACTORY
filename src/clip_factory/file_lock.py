"""Small process-owner lock files with safe recovery after a dead process."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


class LockBusy(RuntimeError):
    pass


def process_is_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def acquire_process_lock(path: str | Path) -> tuple[int, bool]:
    lock = Path(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    recovered = False
    for _ in range(3):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"pid": os.getpid(), "created_at": time.time()}).encode())
            os.fsync(fd)
            return fd, recovered
        except FileExistsError:
            try:
                owner = json.loads(lock.read_text(encoding="utf-8"))
                pid = owner.get("pid")
            except (OSError, json.JSONDecodeError, AttributeError):
                raise LockBusy(f"Lock file exists but its owner cannot be verified: {lock}")
            if process_is_alive(pid):
                raise LockBusy(f"Another process (pid {pid}) holds {lock}.")
            try:
                lock.unlink()
                recovered = True
            except FileNotFoundError:
                pass
    raise LockBusy(f"Could not acquire lock after stale-lock recovery: {lock}")


def release_process_lock(path: str | Path, fd: int) -> None:
    lock = Path(path)
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        owner = json.loads(lock.read_text(encoding="utf-8"))
        if owner.get("pid") == os.getpid():
            lock.unlink(missing_ok=True)
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
