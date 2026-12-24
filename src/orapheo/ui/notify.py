"""Desktop notifications that can be withdrawn (freedesktop ``org.freedesktop.Notifications``).

Qt's tray messages cannot be closed: the « je réfléchis » notice shown while the agent works
must disappear when the answer comes, so it is sent directly over D-Bus (jeepney). The calls
run on a worker thread: a slow notification daemon never freezes the interface.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import logging
import sys

log = logging.getLogger(__name__)

APP_NAME = "Orapheo"
APP_ICON = "orapheo"  # installed by ``orapheo setup``
CALL_TIMEOUT_S = 2.0


class Notifier:
    def __init__(self) -> None:
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="notify")
        self._connection = None
        # No notification daemon reachable: the caller falls back on the tray. Windows has no
        # D-Bus: the tray's messages (Qt, Windows notifications) from the start.
        self.failed = sys.platform == "win32"

    def show(
        self, summary: str, body: str = "", *, timeout_ms: int = 60000, lasting: bool = False
    ) -> concurrent.futures.Future:
        """Show a notification; the future gives its id (0 when it could not be shown).
        ``lasting``: it stays until the user closes it, whatever ``timeout_ms``."""
        return self._executor.submit(self._notify, summary, body, timeout_ms, lasting)

    def close(self, shown: concurrent.futures.Future) -> None:
        """Withdraw a notification given by :meth:`show` (queued after it: never too early)."""
        self._executor.submit(self._close, shown)

    def shutdown(self) -> None:
        """The notifications still to withdraw are withdrawn first (a few milliseconds)."""
        self._executor.submit(self._disconnect)
        self._executor.shutdown(wait=False)

    # --- worker thread ---------------------------------------------------------------------

    def _disconnect(self) -> None:
        if self._connection is not None:
            with contextlib.suppress(Exception):
                self._connection.close()
            self._connection = None

    def _call(self, method: str, signature: str, body: tuple):
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        if self._connection is None:
            self._connection = open_dbus_connection(bus="SESSION")
        address = DBusAddress(
            "/org/freedesktop/Notifications",
            bus_name="org.freedesktop.Notifications",
            interface="org.freedesktop.Notifications",
        )
        message = new_method_call(address, method, signature, body)
        return self._connection.send_and_get_reply(message, timeout=CALL_TIMEOUT_S)

    def _notify(self, summary: str, body: str, timeout_ms: int, lasting: bool = False) -> int:
        hints = {
            "transient": ("b", not lasting),  # not kept in the notification history
            "urgency": ("y", 2 if lasting else 0),  # critical: never expires
            "desktop-entry": ("s", "orapheo"),
        }
        if lasting:
            timeout_ms = 0
        try:
            reply = self._call(
                "Notify", "susssasa{sv}i", (APP_NAME, 0, APP_ICON, summary, body, [], hints, timeout_ms)
            )
            return int(reply.body[0])
        except Exception as exc:
            log.info("Notification not shown: %s", exc)
            self.failed = True
            self._connection = None
            return 0

    def _close(self, shown: concurrent.futures.Future) -> None:
        try:
            notification_id = shown.result(timeout=CALL_TIMEOUT_S)
        except Exception:
            return
        if not notification_id:
            return
        try:
            self._call("CloseNotification", "u", (notification_id,))
        except Exception as exc:
            log.info("Notification not closed: %s", exc)
