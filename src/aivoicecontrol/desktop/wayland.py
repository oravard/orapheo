"""Open windows, as the Wayland compositor knows them: titles, application, which one is active.

Under Wayland, an application does not know reliably whether its window is in front (two
programs both claimed to be active in the accessibility tree); the compositor does. COSMIC
publishes its windows to any client (``ext_foreign_toplevel_list_v1``, with their state
through ``zcosmic_toplevel_info_v1``) and lets one be activated (``zcosmic_toplevel_manager_v1``).

A minimal client of the Wayland wire protocol, written for these few messages: no library
(pywayland would need libwayland's headers to build). Each query opens its own connection.
"""

from __future__ import annotations

import os
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass, field

TIMEOUT_S = 2.0

# zcosmic_toplevel_handle_v1 state values
MAXIMIZED, MINIMIZED, ACTIVATED, FULLSCREEN = 0, 1, 2, 3


class WindowsUnavailable(RuntimeError):
    """No compositor, or one without these protocols (another desktop than COSMIC)."""


@dataclass
class Window:
    id: str  # stable identifier given by the compositor
    title: str = ""
    app_id: str = ""
    states: set[int] = field(default_factory=set)
    _foreign: int = 0  # object ids, within one connection
    _cosmic: int = 0

    @property
    def active(self) -> bool:
        return ACTIVATED in self.states

    @property
    def minimized(self) -> bool:
        return MINIMIZED in self.states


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


class _Reader:
    def __init__(self, payload: bytes) -> None:
        self.data, self.pos = payload, 0

    def uint(self) -> int:
        (value,) = struct.unpack_from("=I", self.data, self.pos)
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

    def dispatch_one(self) -> None:
        while len(self._buffer) < 8 or len(self._buffer) < self._size():
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError as exc:
                raise WindowsUnavailable("the compositor did not answer") from exc
            if not chunk:
                raise WindowsUnavailable("connection to the compositor closed")
            self._buffer += chunk
        oid, word = struct.unpack_from("=II", self._buffer)
        size, opcode = word >> 16, word & 0xFFFF
        payload, self._buffer = self._buffer[8:size], self._buffer[size:]
        handler = self.handlers.get(oid)
        if handler:
            handler(opcode, _Reader(payload))

    def _size(self) -> int:
        return struct.unpack_from("=II", self._buffer)[1] >> 16


# --- the window list ------------------------------------------------------------------------------


class _Session:
    """Registry, toplevel list and COSMIC's info and manager, on one connection."""

    def __init__(self, conn: Connection, *, manage: bool = False) -> None:
        self.conn = conn
        self.globals: dict[str, tuple[int, int]] = {}
        self.windows: dict[int, Window] = {}  # by foreign handle id
        registry = conn.new_id(self._registry_event)
        self.registry = registry
        conn.send(1, 1, _uint(registry))  # wl_display.get_registry
        conn.roundtrip()
        needed = ["ext_foreign_toplevel_list_v1", "zcosmic_toplevel_info_v1"]
        if manage:
            needed += ["zcosmic_toplevel_manager_v1", "wl_seat"]
        missing = [name for name in needed if name not in self.globals]
        if missing or self.globals["zcosmic_toplevel_info_v1"][1] < 2:
            raise WindowsUnavailable(f"window list not offered by this compositor ({', '.join(missing)})")
        self.toplevels = self._bind("ext_foreign_toplevel_list_v1", 1, self._list_event)
        self._info_done = False
        self.info = self._bind("zcosmic_toplevel_info_v1", 2, self._info_event)
        if manage:
            self.manager = self._bind("zcosmic_toplevel_manager_v1", 1, None)
            self.seat = self._bind("wl_seat", 1, None)
        conn.roundtrip()  # the toplevels and their title, app id…
        for window in self.windows.values():
            cosmic = conn.new_id(self._cosmic_handler(window))
            window._cosmic = cosmic
            conn.send(self.info, 1, _uint(cosmic) + _uint(window._foreign))  # get_cosmic_toplevel
        # COSMIC sends the states with its next update (~0.1 s later, not before a roundtrip
        # answers), then ``done``.
        while self.windows and not self._info_done:
            conn.dispatch_one()

    def _info_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 2:  # done
            self._info_done = True

    def _bind(self, interface: str, version: int, handler: Handler | None) -> int:
        name, offered = self.globals[interface]
        oid = self.conn.new_id(handler)
        version = min(version, offered)
        self.conn.send(self.registry, 0, _uint(name) + _string(interface) + _uint(version) + _uint(oid))
        return oid

    def _registry_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # global(name, interface, version)
            name, interface, version = args.uint(), args.string(), args.uint()
            self.globals.setdefault(interface, (name, version))

    def _list_event(self, opcode: int, args: _Reader) -> None:
        if opcode == 0:  # toplevel(new_id): created by the compositor
            handle = args.uint()
            window = Window(id="", _foreign=handle)
            self.windows[handle] = window
            self.conn.handlers[handle] = self._foreign_handler(window)

    def _foreign_handler(self, window: Window) -> Handler:
        def handle(opcode: int, args: _Reader) -> None:
            if opcode == 0:  # closed
                self.windows.pop(window._foreign, None)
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

        return handle


def list_windows(path: str | None = None) -> list[Window]:
    """Open windows, the active one first (then in the compositor's order)."""
    with Connection(path) as conn:
        windows = list(_Session(conn).windows.values())
    return sorted(windows, key=lambda w: not w.active)


def active_window_id(path: str | None = None) -> str | None:
    """The compositor's identifier of the window in front; None if none is (0.2 to 0.3 s)."""
    return next((w.id for w in list_windows(path) if w.active), None)


def activate(window_id: str, path: str | None = None) -> None:
    """Bring a window to the front (and out of minimization)."""
    with Connection(path) as conn:
        session = _Session(conn, manage=True)
        window = next((w for w in session.windows.values() if w.id == window_id), None)
        if window is None:
            raise WindowsUnavailable("this window is closed")
        if window.minimized:
            conn.send(session.manager, 6, _uint(window._cosmic))  # unset_minimized
        conn.send(session.manager, 2, _uint(window._cosmic) + _uint(session.seat))  # activate
        conn.roundtrip()
