"""Open windows under KDE Plasma, whose compositor (KWin) keeps its window protocol
(``org_kde_plasma_window_management``) for its own programs.

KWin runs small scripts given on the session bus (``org.kde.kwin.Scripting``): nothing to
install nor to allow. A script lists the windows, brings one forward or closes it, and sends
its answer back to the connection that asked; it is unloaded at once. About 3 ms (Plasma 6.8,
24 December 2026). The scripts also know Plasma 5's names, not tried.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from orapheo.desktop.wayland import ACTIVATED, FULLSCREEN, MINIMIZED, NotOffered, Window, WindowsUnavailable

KWIN = "org.kde.KWin"
SCRIPTING = "org.kde.kwin.Scripting"
TIMEOUT_S = 2.0
# Added by KWin to the title of a second window of the same name; the application itself does
# not say it (AT-SPI), nor do the other desktops
SAME_NAME = re.compile(r" <\d+>\u200e?$")
NOT_WINDOWS = {"xwaylandvideobridge"}  # an invisible helper

# ``ACTION``, ``WINDOW`` and ``REPLY_TO`` are declared before it. ``special``: the desktop, the
# panels, notifications… (never a dialog nor a utility window).
SCRIPT = """
const windows = workspace.windowList ? workspace.windowList() : workspace.clientList();
let answer = "closed";
if (ACTION === "list") {
    answer = JSON.stringify(windows.filter(w => w.managed !== false && !w.deleted && !w.specialWindow)
        .map(w => ({
            id: String(w.internalId),
            title: String(w.caption || ""),
            app: String(w.resourceClass || w.desktopFileName || ""),
            active: w.active,
            minimized: w.minimized,
            fullscreen: w.fullScreen,
            frame: w.clientGeometry &&
                ["x", "y", "width", "height"].map(side => Number(w.clientGeometry[side])),
        })));
} else {
    const found = windows.find(w => String(w.internalId) === WINDOW);
    if (found) {
        answer = "done";
        if (ACTION === "close") {
            found.closeWindow();
        } else {
            found.minimized = false;
            if (workspace.windowList) workspace.activeWindow = found; else workspace.activeClient = found;
        }
    }
}
callDBus(REPLY_TO, "/org/orapheo/Windows", "org.orapheo.Windows", "Answer", answer);
"""


def is_kde() -> bool:
    return "kde" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")


@contextlib.contextmanager
def _one_at_a_time(folder: Path) -> Iterator[None]:
    """KWin numbers a script by how many are loaded: with two askers at once (the service and
    its MCP servers are separate programs), two scripts could have the same number."""
    with open(folder / "orapheo-kwin.lock", "w") as lock:
        until = time.monotonic() + TIMEOUT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise WindowsUnavailable("KWin is still answering another program") from None
                time.sleep(0.002)
        yield


def _run(action: str, window_id: str = "") -> str:
    """What the script answers."""
    from jeepney.io.blocking import open_dbus_connection

    folder = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    try:
        with _one_at_a_time(folder), open_dbus_connection(bus="SESSION") as connection:
            return _ask(connection, folder, action, window_id)
    except WindowsUnavailable:
        raise
    except Exception as exc:  # no session bus, no answer in time
        raise WindowsUnavailable(f"KWin did not give its windows: {exc!r}") from exc


def _ask(connection: Any, folder: Path, action: str, window_id: str) -> str:
    from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call
    from jeepney.wrappers import DBusErrorResponse, unwrap_msg

    scripting = DBusAddress("/Scripting", bus_name=KWIN, interface=SCRIPTING)
    name = f"orapheo-{uuid.uuid4().hex}"
    path = folder / f"{name}.js"  # read by KWin when the script starts
    given = {"ACTION": action, "WINDOW": window_id, "REPLY_TO": connection.unique_name}
    constants = "".join(f"const {key} = {json.dumps(value)};\n" for key, value in given.items())
    path.write_text(constants + SCRIPT, encoding="utf-8")
    loaded = False
    try:
        message = new_method_call(scripting, "loadScript", "ss", (str(path), name))
        reply = connection.send_and_get_reply(message, timeout=TIMEOUT_S)
        try:
            (number,) = unwrap_msg(reply)
        except DBusErrorResponse as exc:
            raise NotOffered(f"KWin takes no script: {exc.name}") from exc
        if number < 0:
            raise WindowsUnavailable("KWin refused the script")
        loaded = True
        kwin = reply.header.fields.get(HeaderFields.sender)
        script = DBusAddress(f"/Scripting/Script{number}", bus_name=KWIN, interface="org.kde.kwin.Script")
        connection.send(new_method_call(script, "run"))  # its answer may come before the reply
        until = time.monotonic() + TIMEOUT_S
        while True:
            message = connection.receive(timeout=max(until - time.monotonic(), 0.0))
            fields = message.header.fields
            if fields.get(HeaderFields.sender) != kwin:
                continue
            if message.header.message_type == MessageType.method_call:
                return message.body[0]
            if message.header.message_type == MessageType.error:
                raise WindowsUnavailable(f"KWin did not run the script: {message.body}")
    finally:
        if loaded:
            with contextlib.suppress(Exception):
                connection.send_and_get_reply(
                    new_method_call(scripting, "unloadScript", "s", (name,)), timeout=TIMEOUT_S
                )
        path.unlink(missing_ok=True)


def known_windows(*, placed: bool = False) -> list[Window]:
    """The open windows, the one in front first; where they are comes at no cost (``placed``
    changes nothing)."""
    windows = []
    for found in json.loads(_run("list")):
        if found["app"] in NOT_WINDOWS:
            continue
        window = Window(id=found["id"], title=SAME_NAME.sub("", found["title"]), app_id=found["app"])
        states = {ACTIVATED: "active", MINIMIZED: "minimized", FULLSCREEN: "fullscreen"}
        window.states = {state for state, key in states.items() if found.get(key)}
        window.frame = tuple(found["frame"]) if found.get("frame") else None
        windows.append(window)
    return sorted(windows, key=lambda w: not w.active)


def activate(window_id: str) -> None:
    """Bring a window to the front, out of minimization and on its virtual desktop."""
    _done(_run("activate", window_id))


def close(window_id: str) -> None:
    """Ask a window to close, as its close button does."""
    _done(_run("close", window_id))


def _done(answer: str) -> None:
    if answer != "done":
        raise WindowsUnavailable("this window is closed")
