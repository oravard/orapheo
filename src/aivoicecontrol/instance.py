"""Single running instance: two dictation services would type every dictation twice."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_runtime_path

_held: list[int] = []  # file descriptors kept open (the lock lasts as long as the process)


def lock_path() -> Path:
    return user_runtime_path("aivoicecontrol") / "instance.lock"


def acquire_instance_lock(path: Path | None = None) -> bool:
    """Take the per-user instance lock. False when another instance holds it.

    The kernel releases the lock when the process ends, even after a crash.
    """
    try:
        import fcntl
    except ImportError:  # not POSIX (Windows): to be done with the Windows port
        return True
    path = path or lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    _held.append(fd)
    return True


def running_pid(path: Path | None = None) -> str:
    """PID written by the instance holding the lock (for messages), or ''."""
    try:
        return (path or lock_path()).read_text().strip()
    except OSError:
        return ""
