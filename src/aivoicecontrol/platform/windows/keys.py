"""Key names shared with Linux (evdev names, as written in config.toml) and Windows virtual-key
codes: the same configuration works on both systems."""

from __future__ import annotations

import string

_NAMED = {
    "KEY_LEFTCTRL": 0xA2,
    "KEY_RIGHTCTRL": 0xA3,
    "KEY_LEFTSHIFT": 0xA0,
    "KEY_RIGHTSHIFT": 0xA1,
    "KEY_LEFTALT": 0xA4,
    "KEY_RIGHTALT": 0xA5,
    "KEY_LEFTMETA": 0x5B,
    "KEY_RIGHTMETA": 0x5C,
    "KEY_COMPOSE": 0x5D,  # the menu key
    "KEY_CAPSLOCK": 0x14,
    "KEY_NUMLOCK": 0x90,
    "KEY_SCROLLLOCK": 0x91,
    "KEY_PAUSE": 0x13,
    "KEY_SYSRQ": 0x2C,  # Print Screen
    "KEY_INSERT": 0x2D,
    "KEY_DELETE": 0x2E,
    "KEY_HOME": 0x24,
    "KEY_END": 0x23,
    "KEY_PAGEUP": 0x21,
    "KEY_PAGEDOWN": 0x22,
    "KEY_LEFT": 0x25,
    "KEY_UP": 0x26,
    "KEY_RIGHT": 0x27,
    "KEY_DOWN": 0x28,
    "KEY_ESC": 0x1B,
    "KEY_TAB": 0x09,
    "KEY_SPACE": 0x20,
    "KEY_ENTER": 0x0D,
    "KEY_BACKSPACE": 0x08,
    **{f"KEY_F{i}": 0x6F + i for i in range(1, 25)},
    **{f"KEY_{c}": ord(c) for c in string.ascii_uppercase},
    **{f"KEY_{d}": ord(d) for d in string.digits},
}
_BY_CODE = {code: name for name, code in _NAMED.items()}

# Pressed alone, these keys do not move the text cursor (generic Ctrl/Shift/Alt included).
MODIFIERS = frozenset({0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, 0x14, 0x90})


def vk_code(name: str) -> int | None:
    """Virtual-key code of an evdev key name (« KEY_RIGHTCTRL »), or of « VK_0x7B »."""
    if name.upper().startswith("VK_"):
        try:
            return int(name[3:], 0)
        except ValueError:
            return None
    return _NAMED.get(name.upper())


def key_name(code: int) -> str:
    """The evdev name of a virtual-key code; « VK_0x.. » for a key without one."""
    return _BY_CODE.get(code) or f"VK_{code:#04x}"
