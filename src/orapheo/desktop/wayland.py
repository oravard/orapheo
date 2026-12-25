"""Open windows, as the Wayland compositor knows them: titles, application, which one is active.

Under Wayland, an application does not know reliably whether its window is in front (two
programs both claimed to be active in the accessibility tree); the compositor does. COSMIC
publishes its windows to any client (``ext_foreign_toplevel_list_v1``, with their state
through ``zcosmic_toplevel_info_v1``) and lets one be activated (``zcosmic_toplevel_manager_v1``).
GNOME publishes nothing: an extension is asked (platform/linux/gnome_windows.py). KDE keeps its
protocol for its own programs: its compositor is asked by a script (platform/linux/kwin_windows.py).

A minimal client of the Wayland wire protocol, written for these few messages: no library
(pywayland would need libwayland's headers to build). Each query opens its own connection.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import os
import socket
import struct
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

TIMEOUT_S = 2.0

# zcosmic_toplevel_handle_v1 state values
MAXIMIZED, MINIMIZED, ACTIVATED, FULLSCREEN = 0, 1, 2, 3


# Set by the tests on Windows, where no unreachable compositor keeps them off the desktop
NO_DESKTOP_ENV = "ORAPHEO_TESTS_NO_DESKTOP"


class WindowsUnavailable(RuntimeError):
    """No compositor, or one without these protocols (another desktop than COSMIC)."""


class NotOffered(WindowsUnavailable):
    """The compositor does not publish its windows (another desktop than COSMIC)."""


@dataclass
class Window:
    id: str  # stable identifier given by the compositor
    title: str = ""
    app_id: str = ""
    states: set[int] = field(default_factory=set)
    # told by its application, not by the desktop (GNOME without its extension): some windows are
    # then missing, the one in front may be unknown, none can be brought forward nor closed
    by_app: bool = False
    # where it is on the screen (x, y, width, height), when asked (list_windows(placed=True)) and
    # known: the desktop's title bar left out under KDE, included elsewhere
    frame: tuple[float, float, float, float] | None = None
    _foreign: int = 0  # object ids, within one connection
    _cosmic: int = 0

    @property
    def active(self) -> bool:
        return ACTIVATED in self.states

    @property
    def minimized(self) -> bool:
        return MINIMIZED in self.states

    @property
    def label(self) -> str:
        """The program, short: « firefox » for org.mozilla.firefox."""
        return self.app_id.removesuffix(".desktop").split(".")[-1] or "?"


def socket_path() -> str:
    display = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
    if display.startswith("/"):
        return display
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise WindowsUnavailable("XDG_RUNTIME_DIR is not set")
    return os.path.join(runtime, display)


# --- wire format --------------------------------------------------------------------------------


def _uint(value: int) -> bytes:
    return struct.pack("=I", value)


def _string(text: str) -> bytes:
    data = text.encode() + b"\0"
    return _uint(len(data)) + data + b"\0" * (-len(data) % 4)


def _int(value: int) -> bytes:
    return struct.pack("=i", value)


class _Reader:
    def __init__(self, payload: bytes) -> None:
        self.data, self.pos = payload, 0

    def uint(self) -> int:
        (value,) = struct.unpack_from("=I", self.data, self.pos)
        self.pos += 4
        return value

    def int(self) -> int:
        (value,) = struct.unpack_from("=i", self.data, self.pos)
        self.pos += 4
        return value

    def string(self) -> str:
        size = self.uint()
        raw = self.data[self.pos : self.pos + max(size - 1, 0)]
        self.pos += size + (-size % 4)
        return raw.decode(errors="replace")

    def array(self) -> bytes:
        size = self.uint()
        raw = self.data[self.pos : self.pos + size]
        self.pos += size + (-size % 4)
        return raw


Handler = Callable[[int, _Reader], None]


class Connection:
    """One connection to the compositor; objects are numbered by the client from 2."""

    def __init__(self, path: str | None = None) -> None:
        if not hasattr(socket, "AF_UNIX"):  # Windows
            raise WindowsUnavailable("no Wayland compositor on this system")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(TIMEOUT_S)
        try:
            self.sock.connect(path or socket_path())
        except OSError as exc:
            self.sock.close()
            raise WindowsUnavailable(f"no Wayland compositor: {exc}") from exc
        self._next = 2
        self._buffer = b""
        self.handlers: dict[int, Handler] = {1: self._display_event}

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> Connection:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def new_id(self, handler: Handler | None = None) -> int:
        oid, self._next = self._next, self._next + 1
        if handler:
            self.handlers[oid] = handler
        return oid

    def send(self, oid: int, opcode: int, payload: bytes = b"") -> None:
        size = 8 + len(payload)
        self.sock.sendall(_uint(oid) + _uint(size << 16 | opcode) + payload)

    def _display_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # error(object, code, message)
            obj, code, message = args.uint(), args.uint(), args.string()
            raise WindowsUnavailable(f"compositor error on object {obj} ({code}): {message}")

    def roundtrip(self) -> None:
        """Wait until the compositor has handled every request sent so far (wl_display.sync)."""
        done = []
        callback = self.new_id(lambda opcode, args: done.append(True))
        self.send(1, 0, _uint(callback))
        while not done:
            self.dispatch_one()
        self.handlers.pop(callback, None)

    def pending(self) -> bool:
        """A whole message has been received and not handled yet."""
        return len(self._buffer) >= 8 and len(self._buffer) >= self._size()

    def receive(self) -> None:
        """Wait for what the compositor sends next (at most ``timeout``, if the socket has one)."""
        try:
            chunk = self.sock.recv(65536)
        except TimeoutError as exc:
            raise WindowsUnavailable("the compositor did not answer") from exc
        if not chunk:
            raise WindowsUnavailable("connection to the compositor closed")
        self._buffer += chunk

    def dispatch_one(self) -> None:
        while not self.pending():
            self.receive()
        oid, word = struct.unpack_from("=II", self._buffer)
        size, opcode = word >> 16, word & 0xFFFF
        payload, self._buffer = self._buffer[8:size], self._buffer[size:]
        handler = self.handlers.get(oid)
        if handler:
            handler(opcode, _Reader(payload))

    def _size(self) -> int:
        return struct.unpack_from("=II", self._buffer)[1] >> 16


# --- what the compositor offers -------------------------------------------------------------------


@dataclass
class Screen:
    """An output, in the coordinates shared by all of them (« logical »: after the scale)."""

    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    scale: int = 1  # rounded up: 2 for 150 %


class Registry:
    """The compositor's interfaces, and those used bound to objects."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.globals: dict[str, tuple[int, int]] = {}
        self._outputs: list[tuple[int, int]] = []  # every screen's
        self.registry = conn.new_id(self._registry_event)
        conn.send(1, 1, _uint(self.registry))  # wl_display.get_registry
        conn.roundtrip()

    def _registry_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # global(name, interface, version)
            name, interface, version = args.uint(), args.string(), args.uint()
            self.globals.setdefault(interface, (name, version))
            if interface == "wl_output":
                self._outputs.append((name, version))

    def bind(self, interface: str, version: int, handler: Handler | None = None) -> int:
        name, offered = self.globals[interface]
        return self._bind_name(name, interface, min(version, offered), handler)

    def _bind_name(self, name: int, interface: str, version: int, handler: Handler | None) -> int:
        oid = self.conn.new_id(handler)
        self.conn.send(self.registry, 0, _uint(name) + _string(interface) + _uint(version) + _uint(oid))
        return oid

    def screens(self) -> dict[int, Screen]:
        """The screens by the id of their object; their place is known after a roundtrip."""
        found: dict[int, Screen] = {}
        manager = "zxdg_output_manager_v1"
        placing = self.bind(manager, 2) if manager in self.globals else 0
        for name, version in self._outputs:
            screen = Screen()

            def output(opcode: int, args: _Reader, screen: Screen = screen) -> None:
                if opcode == 3:  # scale
                    screen.scale = args.int()

            def placed(opcode: int, args: _Reader, screen: Screen = screen) -> None:
                if opcode == 0:  # logical_position
                    screen.x, screen.y = args.int(), args.int()
                elif opcode == 1:  # logical_size
                    screen.width, screen.height = args.int(), args.int()

            oid = self._bind_name(name, "wl_output", min(version, 2), output)
            found[oid] = screen
            if placing:
                self.conn.send(placing, 1, _uint(self.conn.new_id(placed)) + _uint(oid))
        return found


# --- the window list ------------------------------------------------------------------------------


class _Session(Registry):
    """Registry, toplevel list and COSMIC's info and manager, on one connection. ``placed``: where
    the windows are too."""

    def __init__(self, conn: Connection, *, manage: bool = False, placed: bool = False) -> None:
        self.windows: dict[int, Window] = {}  # by foreign handle id
        self.watching = False  # kept open: the windows opened later are followed too
        super().__init__(conn)
        needed = ["ext_foreign_toplevel_list_v1", "zcosmic_toplevel_info_v1"]
        if manage:
            needed += ["zcosmic_toplevel_manager_v1", "wl_seat"]
        missing = [name for name in needed if name not in self.globals]
        if missing or self.globals["zcosmic_toplevel_info_v1"][1] < 2:
            raise NotOffered(f"window list not offered by this compositor ({', '.join(missing)})")
        # COSMIC only says where a window is to a client that knows the screens already
        self._screens = self.screens() if placed else {}
        self.toplevels = self.bind("ext_foreign_toplevel_list_v1", 1, self._list_event)
        self._info_done = False
        self.info = self.bind("zcosmic_toplevel_info_v1", 2, self._info_event)
        if manage:
            self.manager = self.bind("zcosmic_toplevel_manager_v1", 1)
            self.seat = self.bind("wl_seat", 1)
        conn.roundtrip()  # the toplevels and their title, app id…
        for window in self.windows.values():
            self._follow(window)
        # COSMIC sends the states with its next update (~0.1 s later, not before a roundtrip
        # answers), then ``done``.
        while self.windows and not self._info_done:
            conn.dispatch_one()

    def _follow(self, window: Window) -> None:
        """Ask for the window's states (active, minimized)."""
        cosmic = self.conn.new_id(self._cosmic_handler(window))
        window._cosmic = cosmic
        self.conn.send(self.info, 1, _uint(cosmic) + _uint(window._foreign))  # get_cosmic_toplevel

    def _info_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 2:  # done
            self._info_done = True

    def _list_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # toplevel(new_id): created by the compositor
            handle = args.uint()
            window = Window(id="", _foreign=handle)
            self.windows[handle] = window
            self.conn.handlers[handle] = self._foreign_handler(window)
            if self.watching:
                self._follow(window)

    def _foreign_handler(self, window: Window) -> Handler:
        def handle(opcode: int, args: _Reader) -> None:
            if opcode == 0:  # closed
                self.windows.pop(window._foreign, None)
                if self.watching:  # the handles are destroyed, as the protocol asks
                    self.conn.handlers.pop(window._foreign, None)
                    self.conn.send(window._foreign, 0)  # ext_foreign_toplevel_handle_v1.destroy
                    if window._cosmic:
                        self.conn.handlers.pop(window._cosmic, None)
                        self.conn.send(window._cosmic, 0)  # zcosmic_toplevel_handle_v1.destroy
            elif opcode == 2:
                window.title = args.string()
            elif opcode == 3:
                window.app_id = args.string()
            elif opcode == 4:
                window.id = args.string()

        return handle

    def _cosmic_handler(self, window: Window) -> Handler:
        def handle(opcode: int, args: _Reader) -> None:
            if opcode == 8:  # state(array of uint32)
                raw = args.array()
                window.states = set(struct.unpack(f"={len(raw) // 4}I", raw))
            elif opcode == 9:  # geometry(output, x, y, width, height), from that screen's corner
                screen = self._screens.get(args.uint())
                if screen is not None:
                    x, y, width, height = args.int(), args.int(), args.int(), args.int()
                    window.frame = (screen.x + x, screen.y + y, width, height)

        return handle


def _by_desktop(path: str | None):
    """GNOME's or KDE's own way to its windows, when this is the desktop; None elsewhere, or for
    a given compositor (``path``)."""
    from orapheo.platform.linux import gnome_tray, gnome_windows, kwin_windows

    if path is not None:
        return None
    if gnome_tray.is_gnome():
        return gnome_windows
    return kwin_windows if kwin_windows.is_kde() else None


def list_windows(path: str | None = None, *, placed: bool = False) -> list[Window]:
    """Open windows, the active one first (then in the compositor's order). ``placed``: with
    where they are on the screen (``Window.frame``), when the desktop tells it. On Windows: asked
    to Windows (platform/windows/desktop.py)."""
    if sys.platform == "win32":
        if os.environ.get(NO_DESKTOP_ENV):
            raise WindowsUnavailable("tests : bureau non consulté")
        from orapheo.platform.windows.desktop import list_windows as windows_list

        return windows_list()
    try:
        with Connection(path) as conn:
            windows = list(_Session(conn, placed=placed).windows.values())
    except NotOffered:
        if (desktop := _by_desktop(path)) is None:
            raise
        return desktop.known_windows(placed=placed)
    return sorted(windows, key=lambda w: not w.active)


def active_window_id(path: str | None = None) -> str | None:
    """The compositor's identifier of the window in front; None if none is (0.2 to 0.3 s)."""
    return next((w.id for w in list_windows(path) if w.active), None)


def activate(window_id: str, path: str | None = None) -> None:
    """Bring a window to the front (and out of minimization)."""
    if sys.platform == "win32":
        from orapheo.platform.windows.desktop import activate as windows_activate

        windows_activate(window_id)
        return
    with Connection(path) as conn:
        try:
            session = _Session(conn, manage=True)
        except NotOffered:
            if (desktop := _by_desktop(path)) is None:
                raise
            desktop.activate(window_id)
            return
        window = next((w for w in session.windows.values() if w.id == window_id), None)
        if window is None:
            raise WindowsUnavailable("this window is closed")
        if window.minimized:
            conn.send(session.manager, 6, _uint(window._cosmic))  # unset_minimized
        conn.send(session.manager, 2, _uint(window._cosmic) + _uint(session.seat))  # activate
        conn.roundtrip()


def close(window_id: str, path: str | None = None) -> None:
    """Ask a window to close, as its close button does (the program may still ask to save)."""
    with Connection(path) as conn:
        try:
            session = _Session(conn, manage=True)
        except NotOffered:
            if (desktop := _by_desktop(path)) is None:
                raise
            desktop.close(window_id)
            return
        window = next((w for w in session.windows.values() if w.id == window_id), None)
        if window is None:
            raise WindowsUnavailable("this window is closed")
        conn.send(session.manager, 1, _uint(window._cosmic))  # close
        conn.roundtrip()


class WindowWatcher:
    """The open windows, followed on one connection kept open: the window in front is known
    at once (a single query waits 0.2 to 0.3 s for COSMIC's next update), as it was when a
    request was said. The compositor sends only what changes: nothing to do while idle.

    Started again after a lost connection (compositor restarted); given up on a desktop that
    does not publish its windows (GNOME's extension and KWin answer in a few ms: asked each time)."""

    RETRY_S = (1.0, 5.0, 30.0)

    def __init__(self, path: str | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._session: _Session | None = None  # None until the first states are known
        self._conn: Connection | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="windows", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        conn = self._conn
        if conn is not None:
            with contextlib.suppress(OSError):
                conn.sock.shutdown(socket.SHUT_RDWR)  # wakes the thread up from recv()
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None

    @property
    def ready(self) -> bool:
        return self._session is not None

    def windows(self) -> list[Window] | None:
        """Copies of the open windows, the active one first; None while unknown."""
        with self._lock:
            if self._session is None:
                return None
            windows = [copy.copy(w) for w in self._session.windows.values() if w.id]
        return sorted(windows, key=lambda w: not w.active)

    def front(self) -> Window | None:
        """The window in front; None if none is, or while unknown."""
        return next((w for w in self.windows() or [] if w.active), None)

    def _run(self) -> None:
        try:
            self._follow()
        finally:
            with self._lock:
                self._session = None

    def _follow(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                self._watch()
                failures = 0
            except NotOffered as exc:
                log.debug("Windows not followed: %s", exc)
                return
            except (WindowsUnavailable, OSError) as exc:
                if self._stop.is_set():
                    return
                log.debug("Windows no longer followed: %s", exc)
            with self._lock:
                self._session = None
            delay = self.RETRY_S[min(failures, len(self.RETRY_S) - 1)]
            failures += 1
            if self._stop.wait(delay):
                return

    def _watch(self) -> None:
        with Connection(self._path) as conn:
            self._conn = conn
            try:
                if self._stop.is_set():
                    return
                session = _Session(conn)
                session.watching = True
                conn.sock.settimeout(None)  # the compositor speaks when something changes
                with self._lock:
                    self._session = session
                while not self._stop.is_set():
                    conn.receive()
                    with self._lock:
                        while conn.pending():
                            conn.dispatch_one()
            finally:
                self._conn = None


def front_window(watcher: WindowWatcher | None = None) -> Window | None:
    """The window in front: from ``watcher`` when it follows them, else asked (0.2 to 0.3 s).
    Raises WindowsUnavailable without a compositor publishing its windows.
    On Windows: asked to Windows (platform/windows/desktop.py), at once."""
    if sys.platform == "win32":
        from orapheo.platform.windows.desktop import front_window as windows_front

        return windows_front()
    if watcher is not None and watcher.ready:
        return watcher.front()
    windows = list_windows()
    front = next((w for w in windows if w.active), None)
    if front is None and any(w.by_app for w in windows):  # not « none »: one that does not tell
        raise WindowsUnavailable("window in front unknown")
    return front
