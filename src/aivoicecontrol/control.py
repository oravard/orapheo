"""Local channel to the running service: a command given as text, handled as if it was said.

A Unix socket in the user's runtime folder (``$XDG_RUNTIME_DIR/aivoicecontrol/control.sock``,
readable by the user only). One JSON line per connection, ``{"request": "ouvre…"}``; the service
answers with JSON lines while the request runs, then closes:

- ``{"event": "status", "stage": "dictating", "message": "…", "text": "…"}``: what the
  interface shows (a dictation asked by the request starts, a piece is typed…);
- ``{"event": "question", "text": "Je vais … Je peux y aller ?"}``: a confirmation is asked
  (answered by voice or in its window, as usual);
- ``{"event": "answer", "answer": "…", "error": "…", "turns": n, "duration_s": s,
  "actions": [...], "plan": [...]}``: the request is over.

Used by ``aivc ask --service`` (a shortcut, a script) and by the live trials of chained
commands (spikes/live_chain.py), which play the user's voice on the speakers meanwhile.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from platformdirs import user_runtime_path

log = logging.getLogger(__name__)

Emit = Callable[[dict[str, Any]], None]
MAX_LINE = 64 * 1024


def socket_path() -> Path:
    return user_runtime_path("aivoicecontrol") / "control.sock"


class ControlServer:
    """Accepts commands for ``handle(request, emit)``, which returns once the request is over
    (one thread per connection)."""

    def __init__(self, handle: Callable[[str, Emit], None], path: Path | None = None) -> None:
        self.handle = handle
        self.path = path or socket_path()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()  # left by a previous run (one instance only: instance.py)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)  # the user only
        try:
            sock.bind(str(self.path))
        finally:
            os.umask(old)
        sock.listen(4)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept, name="control", daemon=True)
        self._thread.start()
        log.info("Control channel on %s", self.path)

    def stop(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
            with contextlib.suppress(OSError):
                self.path.unlink()

    def _accept(self) -> None:
        while self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), name="control-request", daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        lock = threading.Lock()

        def emit(event: dict[str, Any]) -> None:
            data = (json.dumps(event, ensure_ascii=False) + "\n").encode()
            with lock, contextlib.suppress(OSError):
                conn.sendall(data)

        with conn:
            try:
                line = conn.makefile("rb").readline(MAX_LINE)
                request = str(json.loads(line or b"{}").get("request") or "").strip()
            except (OSError, ValueError, AttributeError):
                emit({"event": "answer", "error": "commande illisible (JSON attendu)"})
                return
            if not request:
                emit({"event": "answer", "error": "commande vide"})
                return
            try:
                self.handle(request, emit)
            except Exception as exc:  # the client must get an answer
                log.exception("Control request failed")
                emit({"event": "answer", "error": str(exc)})


def send(request: str, path: Path | None = None, timeout_s: float = 3600.0) -> Iterator[dict[str, Any]]:
    """Give a command to the running service; yields its events, the answer last.
    Raises ConnectionError when no service listens."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect(str(path or socket_path()))
    except OSError as exc:
        sock.close()
        raise ConnectionError(f"aucun service AIVoiceControl lancé ({exc})") from exc
    with sock:
        sock.sendall((json.dumps({"request": request}, ensure_ascii=False) + "\n").encode())
        for line in sock.makefile("rb"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            yield event
            if event.get("event") == "answer":
                return
