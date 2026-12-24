"""Single running instance: two dictation services would type every dictation twice.

Orapheo started again while its tray runs: the running one opens its settings (the only way in
on a desktop that shows no tray icon). It is told by a local channel of its own (control.py's,
on another path), open from the start: the service's one waits for the models."""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable
from pathlib import Path

from orapheo.appdirs import runtime_dir
from orapheo.control import UNIX, ControlServer, send

WINDOWS_LOCKED_BYTE = 4096  # beyond the PID written at the start
SHOW = "settings"  # the request, followed by the desktop's activation token when there is one
SHOW_TIMEOUT_S = 5.0  # for the running instance to answer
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


def show_path() -> Path:
    return runtime_dir() / ("tray.sock" if UNIX else "tray.json")


def listen_to_show(show: Callable[[str], None], path: Path | None = None) -> ControlServer:
    """Call ``show(token)`` (on another thread) when Orapheo is started again."""

    def handle(request: str, emit) -> None:
        word, _, token = request.partition(" ")
        if word != SHOW:
            emit({"event": "answer", "error": "unknown request"})
            return
        show(token)
        emit({"event": "answer", "answer": "ok"})

    server = ControlServer(handle, path or show_path())
    server.start()
    return server


def ask_to_show(token: str = "", path: Path | None = None, wait_s: float = SHOW_TIMEOUT_S) -> bool:
    """Have the running instance open its settings. False when it does not answer (``orapheo
    run``, which has no window, or a program that hangs)."""
    if os.name == "nt":  # only the program just started by the user may bring a window forward
        import ctypes

        with contextlib.suppress(ValueError, OSError, AttributeError):
            ctypes.windll.user32.AllowSetForegroundWindow(int(running_pid()))
    path = path or show_path()
    end = time.monotonic() + wait_s
    while True:
        try:
            for event in send(f"{SHOW} {token}".strip(), path, timeout_s=wait_s):
                if event.get("event") == "answer":
                    return not event.get("error")
            return False
        except ConnectionError:  # perhaps just starting: its channel is not open yet
            if time.monotonic() > end:
                return False
            time.sleep(0.2)
        except (OSError, ValueError):
            return False
