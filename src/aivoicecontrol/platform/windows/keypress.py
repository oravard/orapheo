"""Keys pressed in the window in front on Windows (« ctrl+Entrée »), for the assistant's
actions: the key names of desktop/keys.py as virtual keys, a character through the keyboard
layout of the window in front, sent with SendInput."""

from __future__ import annotations

from aivoicecontrol.platform.windows.sendinput import (
    KEYEVENTF_KEYUP,
    Event,
    SendInputInjector,
    _front_layout,
)

KEYEVENTF_EXTENDEDKEY = 0x0001
NAMED = {
    "Return": 0x0D, "Escape": 0x1B, "Tab": 0x09, "space": 0x20, "BackSpace": 0x08, "Delete": 0x2E,
    "Up": 0x26, "Down": 0x28, "Left": 0x25, "Right": 0x27, "Home": 0x24, "End": 0x23,
    "Next": 0x22, "Prior": 0x21, "Insert": 0x2D,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}  # fmt: skip
MODIFIERS = {"ctrl": 0xA2, "shift": 0xA0, "alt": 0xA4, "logo": 0x5B, "altgr": 0xA5}
SHIFT_STATE = ((1, "shift"), (2, "ctrl"), (4, "alt"))  # VkKeyScan bits
EXTENDED = {0x2E, 0x26, 0x28, 0x25, 0x27, 0x24, 0x23, 0x22, 0x21, 0x2D, 0x5B, 0xA5}


class KeyNotOnLayout(ValueError):
    pass


def events_for(combos: list[tuple[list[str], str]], resolve, scan_code) -> list[Event]:
    """Key events pressing each combination in turn: modifiers down, key, modifiers up."""
    events: list[Event] = []
    for modifiers, symbol in combos:
        mods = list(modifiers)
        if symbol in NAMED:
            vk = NAMED[symbol]
        else:
            found = resolve(symbol)
            if found is None:
                raise KeyNotOnLayout(f"touche absente de la disposition du clavier : « {symbol} »")
            vk, shift = found
            mods += [m for bit, m in SHIFT_STATE if shift & bit and m not in mods]
        codes = [MODIFIERS[m] for m in mods]

        def event(code: int, up: bool) -> Event:
            flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if code in EXTENDED else 0)
            return code, scan_code(code), flags

        events += [event(c, False) for c in codes]
        events += [event(vk, False), event(vk, True)]
        events += [event(c, True) for c in reversed(codes)]
    return events


class WindowsKeys:
    """The backend of desktop/keys.py on Windows."""

    def __init__(self) -> None:
        self.injector = SendInputInjector(key_delay_s=0.002)
        self._paster = None

    def press(self, combos: list[tuple[list[str], str]]) -> None:
        resolve, scan_code = _front_layout()
        try:
            events = events_for(combos, resolve, scan_code)
        except KeyNotOnLayout as exc:
            from aivoicecontrol.desktop.keys import KeyNameError

            raise KeyNameError(str(exc)) from exc
        self.injector.send_events(events)

    def type_text(self, text: str) -> None:
        """Pasted, as dictation does (typed key by key, an application lagging behind garbles
        it: Windows 11 Notepad)."""
        if self._paster is None:
            from aivoicecontrol.platform.windows.clipboard import ClipboardInjector

            self._paster = ClipboardInjector(self.injector)
        self._paster.type_text(text)
