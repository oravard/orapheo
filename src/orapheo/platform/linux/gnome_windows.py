"""Open windows under GNOME, which publishes them to no program by itself: neither the Wayland
protocols of desktop/wayland.py, nor its own D-Bus list (``org.gnome.Shell.Introspect``,
refused).

The extension « Window Calls » (extensions.gnome.org) answers on the session bus: the windows,
the one in front, bringing one forward, closing one. It is offered as the tray's is
(gnome_tray.py): GNOME downloads it after asking the user, and it works at once.

An extension only runs on the GNOME versions it names: without it, the applications are asked
through accessibility. GTK, Firefox and LibreOffice say rightly which window is in front;
VSCodium (Electron) never does (GNOME 50, 24 December 2026). Nothing then brings a window
forward nor closes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import Iterator
from typing import Any

from orapheo.desktop.wayland import ACTIVATED, FULLSCREEN, MINIMIZED, NotOffered, Window, WindowsUnavailable
from orapheo.platform.linux import gnome_tray
from orapheo.translations import tr

log = logging.getLogger(__name__)

UUID = "window-calls@domandoman.xyz"
PAGE = "https://extensions.gnome.org/extension/4724/window-calls/"
CALL_TIMEOUT_S = 2.0
# Kinds of windows kept (Meta.WindowType): normal, dialog, modal dialog, utility. Not the
# desktop's icons, docks, menus nor tooltips.
KINDS = {0, 3, 4, 7}
BY_APP = "a11y:"  # starts the id of a window told by its application
APPS_TIMEOUT_S = 2.0
NOT_WINDOWS = {"gnome-shell", "xwaylandvideobridge"}  # the desktop itself, an invisible helper
OFFER = "no-windows-offer"


class _Extension:
    """The extension's methods, on one connection to the session bus."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def call(self, method: str, *window: int) -> Any:
        from jeepney import DBusAddress, new_method_call
        from jeepney.wrappers import DBusErrorResponse, unwrap_msg

        address = DBusAddress(
            "/org/gnome/Shell/Extensions/Windows",
            bus_name="org.gnome.Shell",
            interface="org.gnome.Shell.Extensions.Windows",
        )
        message = new_method_call(address, method, "u" if window else None, window)
        try:
            body = unwrap_msg(self._connection.send_and_get_reply(message, timeout=CALL_TIMEOUT_S))
        except DBusErrorResponse as exc:
            if exc.name.startswith("org.freedesktop.DBus.Error."):  # no such object: not installed
                raise NotOffered("GNOME gives its windows only through an extension") from exc
            raise WindowsUnavailable("this window is closed") from exc  # « winid not found »
        return body[0] if body else None


@contextlib.contextmanager
def _extension() -> Iterator[_Extension]:
    from jeepney.io.blocking import open_dbus_connection

    try:
        with open_dbus_connection(bus="SESSION") as connection:
            yield _Extension(connection)
    except WindowsUnavailable:
        raise
    except Exception as exc:  # no session bus, no answer in time
        raise WindowsUnavailable(f"GNOME did not give its windows: {exc!r}") from exc


def list_windows(*, placed: bool = False) -> list[Window]:
    """The open windows, the one in front first. NotOffered without the extension. ``placed``:
    where they are too (one more question for the one in front)."""
    windows = []
    with _extension() as extension:
        for found in json.loads(extension.call("List")):
            if found.get("window_type") not in KINDS:
                continue
            # its release for GNOME 40 to 44 leaves the titles out of the list
            title = found["title"] if "title" in found else _title(extension, found["id"])
            window = Window(id=str(found["id"]), title=title or "", app_id=found.get("wm_class") or "")
            if found.get("focus"):
                window.states.add(ACTIVATED)
            if found.get("fullscreen"):
                window.states.add(FULLSCREEN)
            windows.append(window)
        for window in windows:
            if window.active and not placed:
                continue
            with contextlib.suppress(WindowsUnavailable):  # closed meanwhile
                details = json.loads(extension.call("Details", int(window.id)))
                if details.get("minimized"):
                    window.states.add(MINIMIZED)
                if all(isinstance(details.get(k), int | float) for k in ("x", "y", "width", "height")):
                    window.frame = (details["x"], details["y"], details["width"], details["height"])
    return sorted(windows, key=lambda w: not w.active)


def _title(extension: _Extension, window_id: int) -> str:
    try:
        return extension.call("GetTitle", window_id)
    except WindowsUnavailable:  # closed meanwhile
        return ""


def known_windows(*, placed: bool = False) -> list[Window]:
    """The windows given by the extension, else those the applications tell (their place then
    unknown)."""
    try:
        return list_windows(placed=placed)
    except NotOffered:
        if found := windows_by_apps():
            return found
        raise


def windows_by_apps() -> list[Window]:
    """The windows as their applications publish them (accessibility), the one in front first
    when exactly one says it is. Empty when nothing can be read."""
    from orapheo.desktop.atspi import Accessibility

    async def ask():
        async with Accessibility() as a11y:
            return await a11y.windows()

    found: list[Any] = []

    def work() -> None:  # a thread: the caller may be inside an event loop
        try:
            found.extend(asyncio.run(asyncio.wait_for(ask(), APPS_TIMEOUT_S)))
        except Exception as exc:
            log.debug("Windows not told by the applications: %r", exc)

    thread = threading.Thread(target=work, name="gnome-windows", daemon=True)
    thread.start()
    thread.join(APPS_TIMEOUT_S + 1)
    windows = [
        (w.active, Window(id=f"{BY_APP}{w.ref[0]}{w.ref[1]}", title=w.title, app_id=w.app, by_app=True))
        for w in list(found)
        if w.title.strip() and w.app not in NOT_WINDOWS
    ]
    active = [window for is_active, window in windows if is_active]
    if len(active) == 1:
        active[0].states.add(ACTIVATED)
    return sorted((window for _, window in windows), key=lambda w: not w.active)


def _only_by_extension(window_id: str) -> None:
    if window_id.startswith(BY_APP):
        raise WindowsUnavailable("GNOME ne le permet pas sans l'extension Window Calls")


def activate(window_id: str) -> None:
    """Bring a window to the front, out of minimization and on its workspace."""
    if window_id.startswith(BY_APP) and any(w.active and w.id == window_id for w in windows_by_apps()):
        return  # already there
    _only_by_extension(window_id)
    with _extension() as extension:
        extension.call("Activate", int(window_id))


def close(window_id: str) -> None:
    """Ask a window to close, as its close button does."""
    _only_by_extension(window_id)
    with _extension() as extension:
        extension.call("Close", int(window_id))


# --- the extension offered ------------------------------------------------------------------


def known() -> bool | None:
    """GNOME's windows are given. None: the session bus does not answer."""
    try:
        with _extension() as extension:
            extension.call("List")
    except NotOffered:
        return False
    except WindowsUnavailable as exc:
        log.debug("Windows not looked for: %s", exc)
        return None
    return True


def turn_on() -> bool:
    """As gnome_tray.turn_on: False when the user said no, TrayError when it failed."""
    return gnome_tray.turn_on(
        (UUID,),
        known,
        tr("l'extension est installée, mais ne répond pas encore : fermer et rouvrir la session"),
    )


def by_hand() -> str:
    return tr("Autre moyen : l'installer depuis {page}").format(page=PAGE)
