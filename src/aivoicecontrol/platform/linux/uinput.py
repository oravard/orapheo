"""Text injection through a kernel virtual keyboard (uinput).

Applications receive ordinary key presses, exactly as from a physical keyboard: works with
every compositor (COSMIC, KDE, GNOME, wlroots, X11) and every toolkit (Electron/Chromium,
Qt, GTK, XWayland, Flatpak). Requires write access to /dev/uinput (``input`` group with
the usual udev rules, or a dedicated rule).

The compositor translates key codes with the user's keyboard layout, so each character is
mapped back to a key and modifiers with :mod:`aivoicecontrol.platform.linux.xkb`.

Caps Lock would invert the case of every letter: the device declares a Caps Lock LED, which
the compositor keeps in sync with the seat's lock state, and Caps Lock is switched off while
typing (then back on).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from evdev import UInput, ecodes

from aivoicecontrol.platform.base import PlatformError, TextInjector
from aivoicecontrol.platform.linux.xkb import CharMap, KeyStroke

log = logging.getLogger(__name__)

VIRTUAL_KEYBOARD_NAME = "AIVoiceControl virtual keyboard"

# A new input device is only picked up by the compositor after a short while;
# keys sent before that are lost.
DEVICE_SETTLE_S = 0.5


class UInputInjector(TextInjector):
    def __init__(
        self,
        char_map: CharMap,
        *,
        key_delay_s: float = 0.0005,
        fallback: TextInjector | None = None,
        device_factory: Callable[[set[int]], UInput] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """``fallback`` types the characters the layout cannot produce (skipped if None)."""
        self.char_map = char_map
        self.key_delay_s = key_delay_s
        self.fallback = fallback
        self._sleep = sleep
        factory = device_factory or _create_device
        self._device = factory(char_map.key_codes() | {ecodes.KEY_BACKSPACE, ecodes.KEY_CAPSLOCK})
        self._ready_at = time.monotonic() + DEVICE_SETTLE_S

    def close(self) -> None:
        self._device.close()

    def _wait_until_ready(self) -> None:
        wait = self._ready_at - time.monotonic()
        if wait > 0:
            self._sleep(wait)

    def delete_backward(self, count: int) -> None:
        if count <= 0:
            return
        self._wait_until_ready()
        for _ in range(count):
            self._press(KeyStroke(ecodes.KEY_BACKSPACE))

    def type_text(self, text: str) -> None:
        if not text:
            return
        self._wait_until_ready()
        caps_lock = self.caps_lock_on()
        if caps_lock:
            self._press(KeyStroke(ecodes.KEY_CAPSLOCK))
        try:
            unmapped: list[str] = []
            for char in text:
                strokes = self.char_map.strokes_for(char)
                if strokes is None:
                    unmapped.append(char)
                    continue
                self._flush_unmapped(unmapped)
                for stroke in strokes:
                    self._press(stroke)
            self._flush_unmapped(unmapped)
        finally:
            if caps_lock:
                self._press(KeyStroke(ecodes.KEY_CAPSLOCK))

    def press_strokes(self, strokes: list[KeyStroke]) -> None:
        """Key presses with their modifiers held (« ctrl+s », Entrée…)."""
        self._wait_until_ready()
        for stroke in strokes:
            self._press(stroke)

    def caps_lock_on(self) -> bool:
        """Caps Lock state, from the LED the compositor sets on the virtual device.

        False when unknown (compositor not syncing LEDs to new devices).
        """
        try:
            return ecodes.LED_CAPSL in self._device.device.leds()
        except (AttributeError, OSError):
            return False

    def _flush_unmapped(self, chars: list[str]) -> None:
        if not chars:
            return
        run = "".join(chars)
        chars.clear()
        if self.fallback is None:
            log.warning("Characters not available on layout %s, skipped: %r", self.char_map.layout, run)
            return
        self.fallback.type_text(run)

    def _emit(self, code: int, value: int) -> None:
        self._device.write(ecodes.EV_KEY, code, value)
        self._device.syn()
        self._sleep(self.key_delay_s)

    def _press(self, stroke: KeyStroke) -> None:
        for mod in stroke.mods:
            self._emit(mod, 1)
        self._emit(stroke.code, 1)
        self._emit(stroke.code, 0)
        for mod in reversed(stroke.mods):
            self._emit(mod, 0)


def _create_device(key_codes: set[int]) -> UInput:
    try:
        return UInput(
            {ecodes.EV_KEY: sorted(key_codes), ecodes.EV_LED: [ecodes.LED_CAPSL]}, name=VIRTUAL_KEYBOARD_NAME
        )
    except Exception as exc:  # UInputError, PermissionError…
        raise PlatformError(
            f"Cannot create a virtual keyboard ({exc}). Write access to /dev/uinput is required "
            "(membership of the 'input' group with a udev rule granting it)."
        ) from exc
