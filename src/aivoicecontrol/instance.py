"""Single running instance: two dictation services would type every dictation twice."""

from __future__ import annotations

import os
from pathlib import Path

from aivoicecontrol.appdirs import runtime_dir

WINDOWS_LOCKED_BYTE = 4096  # beyond the PID written at the start
_held: list[int] = []  # file descriptors kept open (the lock lasts as long as the process)


def lock_path() -> Path:
    return runtime_dir() / "instance.lock"


def acquire_instance_lock(path: Path | None = None) -> bool:
    """Take the per-user instance lock. False when another instance holds it.

    The kernel releases the lock when the process ends, even after a crash.
    """
    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _lock(fd)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    _held.append(fd)
    return True


def _lock(fd: int) -> None:
    """Lock the file for this process; OSError when another one holds it."""
    try:
        import fcntl
    except ImportError:  # Windows: a byte locked far from the PID, which others can still read
        import msvcrt

        os.lseek(fd, WINDOWS_LOCKED_BYTE, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        os.lseek(fd, 0, os.SEEK_SET)
        return
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def running_pid(path: Path | None = None) -> str:
    """PID written by the instance holding the lock (for messages), or ''."""
    try:
        return (path or lock_path()).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
