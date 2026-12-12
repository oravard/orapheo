"""A request that can still be taken back or cancelled.

- **taken back** (hands-free catch-back): right after a request is sent, the user may go on
  speaking (« …ouvre le dossier Images. Non, Vidéos »): the request is withdrawn and sent again,
  completed (SPEC.md §4.4). Only possible while it has had no effect: once a tool is about to be
  called, or an answer given, the request is *committed* and can no longer be taken back. Both
  sides race from different threads: whichever comes first wins.
- **cancelled** (« laisse tomber », SPEC.md §4.3): possible at any time, committed or not; what
  is under way stops at the next step (the model's reply is not waited for, no further tool is
  called), what is done is not undone. The request is then answered as cancelled.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)


class RequestWithdrawn(Exception):
    """The request was taken back or cancelled: stop there."""


class Ticket:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = "pending"  # "committed", "retracted" or "cancelled"
        self._on_retract: list[Callable[[], None]] = []
        self._on_stop: list[Callable[[], None]] = []

    @property
    def retracted(self) -> bool:
        return self._state == "retracted"

    @property
    def cancelled(self) -> bool:
        return self._state == "cancelled"

    @property
    def stopped(self) -> bool:
        """Taken back or cancelled."""
        return self._state in ("retracted", "cancelled")

    def retract(self) -> bool:
        """Withdraw the request (any thread). False if it has already had an effect."""
        with self._lock:
            if self._state != "pending":
                return self._state == "retracted"
            self._state = "retracted"
            callbacks = [*self._on_retract, *self._on_stop]
            self._on_retract, self._on_stop = [], []
        self._call(callbacks)
        return True

    def cancel(self) -> bool:
        """Stop the request (any thread), whatever it has done. False if already stopped."""
        return Ticket.cancel_all([self]) == 1

    @staticmethod
    def cancel_all(tickets: list[Ticket]) -> int:
        """Stop several requests: all are marked first, then the one under way is told. Told
        one by one, the request under way could stop before the next is marked, and the next
        one start (seen on Windows). Returns how many were stopped."""
        callbacks = []
        stopped = 0
        for ticket in tickets:
            with ticket._lock:
                if ticket._state in ("retracted", "cancelled"):
                    continue
                ticket._state = "cancelled"
                callbacks += ticket._on_stop
                ticket._on_retract, ticket._on_stop = [], []
                stopped += 1
        Ticket._call(callbacks)
        return stopped

    def commit(self) -> bool:
        """The request is about to act or answer. False if it was stopped: stop there."""
        with self._lock:
            if self._state in ("retracted", "cancelled"):
                return False
            self._state = "committed"
            return True

    def on_retract(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` when the request is taken back (at once if it already is)."""
        self._register(self._on_retract, callback, "retracted")

    def on_stop(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` when the request is taken back or cancelled (at once if it is)."""
        self._register(self._on_stop, callback, None)

    def _register(self, callbacks: list, callback: Callable[[], None], state: str | None) -> None:
        with self._lock:
            done = self._state == state if state else self._state in ("retracted", "cancelled")
            if not done:
                if self._state not in ("retracted", "cancelled"):
                    callbacks.append(callback)
                return
        self._call([callback])

    @staticmethod
    def _call(callbacks: list[Callable[[], None]]) -> None:
        for callback in callbacks:
            try:
                callback()
            except Exception:
                log.exception("Request stop callback failed")
