"""A hands-free request that can still be taken back.

Right after a request is sent, the user may go on speaking (« …ouvre le dossier Images. Non,
Vidéos »): the request is then withdrawn and sent again, completed (SPEC.md §4.4). This is only
possible while it has had no effect: once a tool is about to be called, or an answer given, the
request is *committed* and can no longer be withdrawn. Both sides race from different threads:
whichever comes first wins.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)


class RequestWithdrawn(Exception):
    """The request was taken back before it had any effect: nothing to answer."""


class Ticket:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = "pending"  # "committed" or "retracted"
        self._callbacks: list[Callable[[], None]] = []

    @property
    def retracted(self) -> bool:
        return self._state == "retracted"

    def retract(self) -> bool:
        """Withdraw the request (any thread). False if it has already had an effect."""
        with self._lock:
            if self._state == "committed":
                return False
            first = self._state == "pending"
            self._state = "retracted"
            callbacks, self._callbacks = self._callbacks, []
        if first:
            for callback in callbacks:
                self._call(callback)
        return True

    def commit(self) -> bool:
        """The request is about to act or answer. False if it was withdrawn: stop there."""
        with self._lock:
            if self._state == "retracted":
                return False
            self._state = "committed"
            return True

    def on_retract(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` when the request is withdrawn (at once if it already is)."""
        with self._lock:
            if self._state != "retracted":
                self._callbacks.append(callback)
                return
        self._call(callback)

    @staticmethod
    def _call(callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception:
            log.exception("Request withdrawal callback failed")
