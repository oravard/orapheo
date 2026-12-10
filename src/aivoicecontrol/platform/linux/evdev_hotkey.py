"""Push-to-talk hotkey read directly from the kernel input devices (evdev).

Works on any Wayland compositor or X11. Requires read access to /dev/input/event*
(membership of the ``input`` group). Only the hotkey and "another key was pressed"
are ever used: key identities other than the hotkey are neither logged nor stored.
The devices are not grabbed, so the key still reaches the applications.
"""

from __future__ import annotations

import logging
import selectors
import threading
import time

import evdev
from evdev import ecodes

from aivoicecontrol.platform.base import Callback, HotkeyBackend, PlatformError
from aivoicecontrol.platform.linux.uinput import VIRTUAL_KEYBOARD_NAME
from aivoicecontrol.platform.ptt import PttEvent, PushToTalkFilter

log = logging.getLogger(__name__)

RESCAN_INTERVAL_S = 2.0  # hot-plugged keyboards are picked up within this delay
# Pressed alone, these keys do not move the text cursor (``on_other_key`` ignores them).
MODIFIERS = frozenset(
    ecodes.ecodes[name]
    for name in (
        "KEY_LEFTCTRL",
        "KEY_RIGHTCTRL",
        "KEY_LEFTSHIFT",
        "KEY_RIGHTSHIFT",
        "KEY_LEFTALT",
        "KEY_RIGHTALT",
        "KEY_LEFTMETA",
        "KEY_RIGHTMETA",
        "KEY_CAPSLOCK",
        "KEY_NUMLOCK",
    )
)


def _is_keyboard(dev: evdev.InputDevice) -> bool:
    if dev.name == VIRTUAL_KEYBOARD_NAME:
        return False  # our own text injection device
    keys = dev.capabilities().get(ecodes.EV_KEY, [])
    return ecodes.KEY_A in keys and ecodes.KEY_ENTER in keys


def list_keyboards() -> list[tuple[str, str]]:
    """(path, name) of the keyboards readable by the current user."""
    found = []
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError:
            continue
        try:  # InputDevice is not a context manager in python-evdev 2.x
            if _is_keyboard(dev):
                found.append((path, dev.name))
        finally:
            dev.close()
    return found


class EvdevHotkey(HotkeyBackend):
    def __init__(self, key_name: str = "KEY_RIGHTCTRL", min_hold_s: float = 0.3) -> None:
        code = ecodes.ecodes.get(key_name)
        if not isinstance(code, int):
            raise PlatformError(f"Unknown key name: {key_name!r} (expected an evdev name like KEY_RIGHTCTRL)")
        self._filter = PushToTalkFilter(code, min_hold_s)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._on_other_key: Callback | None = None

    def start(
        self,
        on_start: Callback,
        on_finish: Callback,
        on_cancel: Callback,
        on_double_tap: Callback | None = None,
        on_other_key: Callback | None = None,
    ) -> None:
        if self._thread is not None:
            return
        handlers = {
            PttEvent.START: on_start,
            PttEvent.FINISH: on_finish,
            PttEvent.CANCEL: on_cancel,
            PttEvent.DOUBLE_TAP: on_double_tap or on_cancel,
        }
        if not list_keyboards():
            raise PlatformError(
                "No readable keyboard found in /dev/input. "
                "Is the user a member of the 'input' group (and logged in again since)?"
            )
        self._stop.clear()
        self._on_other_key = on_other_key
        self._thread = threading.Thread(target=self._run, args=(handlers,), name="evdev-hotkey", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _scan(self, sel: selectors.BaseSelector, open_devs: dict[str, evdev.InputDevice]) -> int:
        """Register keyboards not yet open. Returns how many keyboards are open."""
        for path in evdev.list_devices():
            if path in open_devs:
                continue
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue  # no permission or device vanished
            if _is_keyboard(dev):
                open_devs[path] = dev
                sel.register(dev, selectors.EVENT_READ)
                log.info("Listening to keyboard %s (%s)", dev.name, path)
            else:
                dev.close()
        return len(open_devs)

    def _run(self, handlers: dict[PttEvent, Callback]) -> None:
        sel = selectors.DefaultSelector()
        open_devs: dict[str, evdev.InputDevice] = {}
        next_scan = 0.0
        try:
            while not self._stop.is_set():
                if time.monotonic() >= next_scan:
                    self._scan(sel, open_devs)
                    next_scan = time.monotonic() + RESCAN_INTERVAL_S
                for key, _ in sel.select(timeout=0.5):
                    dev = key.fileobj
                    try:
                        events = list(dev.read())
                    except OSError:  # unplugged
                        log.info("Keyboard removed: %s", dev.path)
                        sel.unregister(dev)
                        open_devs.pop(dev.path, None)
                        dev.close()
                        continue
                    for ev in events:
                        if ev.type != ecodes.EV_KEY:
                            continue
                        if (
                            self._on_other_key is not None
                            and ev.value == 1  # pressed (not released nor repeated)
                            and ev.code != self._filter.key
                            and ev.code not in MODIFIERS
                        ):
                            try:
                                self._on_other_key()  # which key is neither kept nor logged
                            except Exception:
                                log.exception("Key callback failed")
                        result = self._filter.feed(ev.code, ev.value, ev.timestamp())
                        if result is not None:
                            try:
                                handlers[result]()
                            except Exception:
                                log.exception("Hotkey callback failed")
        finally:
            for dev in open_devs.values():
                dev.close()
            sel.close()


def key_name(code: int) -> str:
    """evdev name of a key code (the first one when the code has aliases)."""
    name = ecodes.KEY.get(code) or ecodes.BTN.get(code) or f"KEY_{code}"
    if isinstance(name, (list, tuple)):  # aliases: skip range markers such as KEY_MIN_INTERESTING
        name = next((n for n in name if "_MIN_" not in n and "_MAX" not in n), name[0])
    return name


def capture_key(timeout_s: float = 10.0, cancel: threading.Event | None = None) -> str | None:
    """Wait for the next key pressed on any keyboard; its evdev name, or None (timeout/cancel)."""
    cancel = cancel or threading.Event()
    deadline = time.monotonic() + timeout_s
    devices = []
    for path, _ in list_keyboards():
        try:
            devices.append(evdev.InputDevice(path))
        except OSError:
            continue
    if not devices:
        raise PlatformError("No readable keyboard found in /dev/input (is the user in the 'input' group?)")
    sel = selectors.DefaultSelector()
    try:
        for dev in devices:
            sel.register(dev, selectors.EVENT_READ)
        while not cancel.is_set() and time.monotonic() < deadline:
            for key, _ in sel.select(timeout=0.2):
                try:
                    events = list(key.fileobj.read())
                except OSError:
                    continue
                for ev in events:
                    if ev.type == ecodes.EV_KEY and ev.value == 1:
                        return key_name(ev.code)
        return None
    finally:
        sel.close()
        for dev in devices:
            dev.close()
