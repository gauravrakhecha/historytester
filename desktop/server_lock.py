"""Exclusive lifetime lock for the QuantDesk desktop server process."""
from __future__ import annotations

import json
import os
from pathlib import Path

from userdata import runtime_dir

LOCK_NAME = "server.lock"
META_NAME = "state.json"
_HELD_FD: int | None = None


def lock_path() -> Path:
    return runtime_dir() / LOCK_NAME


def meta_path() -> Path:
    return runtime_dir() / META_NAME


def _try_exclusive(fd: int) -> bool:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def acquire_server_lock() -> bool:
    """Take the lifetime lock. Return False if another server already holds it."""
    global _HELD_FD
    if _HELD_FD is not None:
        return True
    path = lock_path()
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    if not _try_exclusive(fd):
        os.close(fd)
        return False
    _HELD_FD = fd
    return True


def release_server_lock() -> None:
    global _HELD_FD
    if _HELD_FD is None:
        return
    _unlock(_HELD_FD)
    os.close(_HELD_FD)
    _HELD_FD = None


def server_lock_held() -> bool:
    path = lock_path()
    if not path.exists():
        return False
    fd = os.open(str(path), os.O_RDWR)
    try:
        if _try_exclusive(fd):
            _unlock(fd)
            return False
        return True
    finally:
        os.close(fd)


def write_server_meta(data: dict) -> None:
    path = meta_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_server_meta() -> dict:
    path = meta_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def clear_server_meta() -> None:
    path = meta_path()
    if path.exists():
        path.unlink()
