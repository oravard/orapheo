"""Typing on Windows: SendInput, with the keys of the keyboard layout.

A character on the layout of the window in front is typed with its key and modifiers
(``VkKeyScanEx``), as the user would. The others (« », ’, no-break spaces, ê behind a dead
key…) are sent as Unicode characters (KEYEVENTF_UNICODE, the VK_PACKET key).

Windows only finds the character of a VK_PACKET key when the application handles it, and then
takes the *last* one sent: an application lagging behind (Windows 11 Notepad after about fifteen
characters) gets the last character for every key still waiting (« Première 66666… »).
Real keys keep their order and their modifiers in the queue; Unicode characters are sent one
at a time, spaced out. A line break and a tab are the Enter and Tab keys. Caps Lock is turned
off while typing (it would invert letters), then on again.
"""

from __future__ import annotations

import ctypes
import logging
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from aivoicecontrol.platform.base import PlatformError, TextInjector

log = logging.getLogger(__name__)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_BACK, VK_TAB, VK_RETURN, VK_CAPITAL = 0x08, 0x09, 0x0D, 0x14
VK_LSHIFT, VK_LCONTROL, VK_LMENU = 0xA0, 0xA2, 0xA4
MODIFIER_KEYS = ((1, VK_LSHIFT), (2, VK_LCONTROL), (4, VK_LMENU))  # VkKeyScan shift state bits
KEYS = {"\n": VK_RETURN, "\r": None, "\t": VK_TAB}  # None: skipped (« \r\n » is one Enter)
BATCH = 64  # key events per SendInput call
UNICODE_GAP_S = 0.03  # between two Unicode characters: the first is handled before the next

Event = tuple[int, int, int]  # virtual key, scan code (or UTF-16 unit), flags
# The key and shift state (bits: 1 Shift, 2 Ctrl, 4 Alt) typing a character, None if none does
Resolver = Callable[[str], "tuple[int, int] | None"]


@dataclass
class Chunk:
    events: list[Event]
    unicode: bool = False  # a Unicode character: sent alone, spaced from the previous one


def _press(vk: int, scan: int = 0) -> list[Event]:
    return [(vk, scan, 0), (vk, scan, KEYEVENTF_KEYUP)]


def chunks_for(text: str, resolve: Resolver, scan_code: Callable[[int], int] = lambda vk: 0) -> list[Chunk]:
    """The key events typing ``text``: runs of real keys, and Unicode characters on their own.
    Characters beyond the BMP (emoji) are sent as their two UTF-16 surrogates."""
    chunks: list[Chunk] = []

    def keys(events: list[Event]) -> None:
        if chunks and not chunks[-1].unicode:
            chunks[-1].events += events
        else:
            chunks.append(Chunk(events))

    for char in text:
        if char in KEYS:
            if (vk := KEYS[char]) is not None:
                keys(_press(vk, scan_code(vk)))
            continue
        found = resolve(char)
        if found is not None:
            vk, shift = found
            mods = [m for bit, m in MODIFIER_KEYS if shift & bit]
            events = [(m, scan_code(m), 0) for m in mods] + _press(vk, scan_code(vk))
            keys(events + [(m, scan_code(m), KEYEVENTF_KEYUP) for m in reversed(mods)])
            continue
        data = char.encode("utf-16-le")
        units = [int.from_bytes(data[i : i + 2], "little") for i in range(0, len(data), 2)]
        events = []
        for unit in units:
            events += [(0, unit, KEYEVENTF_UNICODE), (0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
        chunks.append(Chunk(events, unicode=True))
    return chunks


class SendInputInjector(TextInjector):
    def __init__(
        self,
        *,
        key_delay_s: float = 0.0005,
        send: Callable[[list[Event]], int] | None = None,
        layout: Callable[[], tuple[Resolver, Callable[[int], int]]] | None = None,
        caps_lock: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``layout``: the resolver of the window in front and its scan codes."""
        self.key_delay_s = key_delay_s
        self._send = send or _send_input
        self._layout = layout or _front_layout
        self._caps_lock = caps_lock or _caps_lock_on
        self._sleep = sleep
        self._clock = clock
        self._last_unicode = float("-inf")

    def type_text(self, text: str) -> None:
        if not text:
            return
        resolve, scan_code = self._layout()
        chunks = chunks_for(text, resolve, scan_code)
        caps = self._caps_lock() and any(not c.unicode for c in chunks)
        if caps:
            self._send_all(_press(VK_CAPITAL))
        try:
            for chunk in chunks:
                if chunk.unicode:
                    wait = self._last_unicode + UNICODE_GAP_S - self._clock()
                    if wait > 0:
                        self._sleep(wait)
                self._send_all(chunk.events)
                if chunk.unicode:
                    self._last_unicode = self._clock()
        finally:
            if caps:
                self._send_all(_press(VK_CAPITAL))

    def delete_backward(self, count: int) -> None:
        self._send_all([e for _ in range(max(count, 0)) for e in _press(VK_BACK)])

    def press_keys(self, keys: list[int]) -> None:
        """Press and release virtual keys, one after the other."""
        self._send_all([e for vk in keys for e in _press(vk)])

    def send_events(self, events: list[Event]) -> None:
        """Key events as they are (virtual key, scan code, flags)."""
        self._send_all(events)

    def _send_all(self, events: list[Event]) -> None:
        for i in range(0, len(events), BATCH):
            batch = events[i : i + BATCH]
            if self._send(batch) != len(batch):
                # Refused by Windows: a window of an administrator program is in front (UIPI).
                raise PlatformError(
                    "Windows a refusé la saisie (fenêtre d'un programme lancé en administrateur ?)"
                )
            self._sleep(self.key_delay_s * len(batch))


# --- Windows calls --------------------------------------------------------------------------


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]  # the largest member sets the size


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_user32 = None


def _user() -> ctypes.WinDLL:
    global _user32
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetKeyboardLayout.argtypes = [wintypes.DWORD]
        u.GetKeyboardLayout.restype = wintypes.HKL
        u.VkKeyScanExW.argtypes = [wintypes.WCHAR, wintypes.HKL]
        u.VkKeyScanExW.restype = ctypes.c_short
        u.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.HKL]
        u.MapVirtualKeyExW.restype = wintypes.UINT
        u.ToUnicodeEx.argtypes = [
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_ubyte),
            wintypes.LPWSTR,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.HKL,
        ]
        u.GetKeyState.argtypes = [ctypes.c_int]
        u.GetKeyState.restype = ctypes.c_short
        _user32 = u
    return _user32


def _send_input(events: list[Event]) -> int:
    inputs = (_INPUT * len(events))()
    for item, (vk, scan, flags) in zip(inputs, events, strict=True):
        item.type = INPUT_KEYBOARD
        item.u.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
    return _user().SendInput(len(events), inputs, ctypes.sizeof(_INPUT))


def _caps_lock_on() -> bool:
    return bool(_user().GetKeyState(VK_CAPITAL) & 1)


def _front_layout() -> tuple[Resolver, Callable[[int], int]]:
    """The keyboard layout of the window in front (each window has its own)."""
    u = _user()
    thread = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
    hkl = u.GetKeyboardLayout(thread)
    cache: dict[str, tuple[int, int] | None] = {}

    def resolve(char: str) -> tuple[int, int] | None:
        if char not in cache:
            cache[char] = _key_for(u, char, hkl)
        return cache[char]

    return resolve, lambda vk: u.MapVirtualKeyExW(vk, 0, hkl)  # MAPVK_VK_TO_VSC


def _key_for(u, char: str, hkl) -> tuple[int, int] | None:
    """The key and shift state typing ``char`` on the layout, checked: it gives exactly this
    character, not through a dead key (« ^ » would wait for the next letter)."""
    if len(char) != 1 or ord(char) > 0xFFFF:
        return None
    found = u.VkKeyScanExW(char, hkl)
    if found == -1:
        return None
    vk, shift = found & 0xFF, (found >> 8) & 0xFF
    if shift & ~7:  # Hankaku and other states: not typed here
        return None
    state = (ctypes.c_ubyte * 256)()
    for bit, mod in ((1, 0x10), (2, 0x11), (4, 0x12)):  # VK_SHIFT, VK_CONTROL, VK_MENU
        if shift & bit:
            state[mod] = 0x80
    buffer = ctypes.create_unicode_buffer(8)
    # Flag 4: the keyboard state (dead keys under way) is left untouched (Windows 10 1607+).
    count = u.ToUnicodeEx(vk, u.MapVirtualKeyExW(vk, 0, hkl), state, buffer, 8, 4, hkl)
    if count != 1 or buffer.value[:1] != char:
        return None
    return vk, shift
