"""Keyboard layout knowledge: which key (and modifiers) produces each character.

A uinput virtual keyboard sends physical key codes; the compositor turns them into
characters with the user's XKB layout. To type a character we therefore need the reverse
mapping, computed here from the layout with libxkbcommon (called through ctypes: the
library is present on every Linux desktop, so no extra dependency).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import logging
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from evdev import ecodes

from orapheo.platform.base import PlatformError

log = logging.getLogger(__name__)

XKB_EVDEV_OFFSET = 8  # XKB keycode = evdev keycode + 8

# Combining mark (from NFD decomposition) -> XKB dead key name, for characters that
# the layout cannot type directly.
DEAD_KEYS = {
    "\u0300": "dead_grave",
    "\u0301": "dead_acute",
    "\u0302": "dead_circumflex",
    "\u0303": "dead_tilde",
    "\u0304": "dead_macron",
    "\u0306": "dead_breve",
    "\u0308": "dead_diaeresis",
    "\u030a": "dead_abovering",
    "\u030c": "dead_caron",
    "\u0327": "dead_cedilla",
    "\u0328": "dead_ogonek",
}

# Characters whose key has no Unicode keysym (or one that is ambiguous).
SPECIAL_KEYS = {"\n": ecodes.KEY_ENTER, "\t": ecodes.KEY_TAB}


@dataclass(frozen=True)
class KeyStroke:
    """One key press: modifiers held (evdev codes, pressed in order) then the key."""

    code: int
    mods: tuple[int, ...] = ()


@dataclass(frozen=True)
class LayoutName:
    layout: str = "us"
    variant: str = ""
    model: str = ""
    options: str = ""

    def __str__(self) -> str:
        return f"{self.layout}({self.variant})" if self.variant else self.layout


class CharMap:
    """Character -> key strokes for one keyboard layout."""

    def __init__(self, direct: dict[str, KeyStroke], dead: dict[str, KeyStroke], layout: LayoutName):
        self.direct = direct
        self.dead = dead
        self.layout = layout

    def strokes_for(self, char: str) -> list[KeyStroke] | None:
        """Key strokes typing ``char``, or None if the layout cannot produce it."""
        if char in SPECIAL_KEYS:
            return [KeyStroke(SPECIAL_KEYS[char])]
        if stroke := self.direct.get(char):
            return [stroke]
        # Accented letter missing from the layout: dead key + base letter.
        decomposed = unicodedata.normalize("NFD", char)
        if len(decomposed) == 2:
            base, mark = decomposed
            dead = self.dead.get(DEAD_KEYS.get(mark, ""))
            if dead and base in self.direct:
                return [dead, self.direct[base]]
        return None

    def missing(self, text: str) -> list[str]:
        """The characters of ``text`` this layout cannot type."""
        return [char for char in text if self.strokes_for(char) is None]

    def key_codes(self) -> set[int]:
        """Every evdev key code this map may press (for the virtual device capabilities)."""
        codes = set(SPECIAL_KEYS.values())
        for stroke in (*self.direct.values(), *self.dead.values()):
            codes.add(stroke.code)
            codes.update(stroke.mods)
        return codes


# --- libxkbcommon through ctypes ------------------------------------------------------


class _RuleNames(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]


def _load_libxkbcommon() -> ctypes.CDLL:
    name = ctypes.util.find_library("xkbcommon") or "libxkbcommon.so.0"
    try:
        lib = ctypes.CDLL(name)
    except OSError as exc:
        raise PlatformError(f"libxkbcommon not found ({exc})") from exc
    vp, u32, sz = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t
    sigs = {
        "xkb_context_new": ([ctypes.c_int], vp),
        "xkb_context_unref": ([vp], None),
        "xkb_keymap_new_from_names": ([vp, ctypes.POINTER(_RuleNames), ctypes.c_int], vp),
        "xkb_keymap_unref": ([vp], None),
        "xkb_keymap_min_keycode": ([vp], u32),
        "xkb_keymap_max_keycode": ([vp], u32),
        "xkb_keymap_mod_get_index": ([vp, ctypes.c_char_p], u32),
        "xkb_keymap_num_layouts_for_key": ([vp, u32], u32),
        "xkb_keymap_num_levels_for_key": ([vp, u32, u32], u32),
        "xkb_keymap_key_get_syms_by_level": (
            [vp, u32, u32, u32, ctypes.POINTER(ctypes.POINTER(u32))],
            ctypes.c_int,
        ),
        "xkb_keymap_key_get_mods_for_level": ([vp, u32, u32, u32, ctypes.POINTER(u32), sz], sz),
        "xkb_keysym_to_utf32": ([u32], u32),
        "xkb_keysym_get_name": ([u32, ctypes.c_char_p, sz], ctypes.c_int),
    }
    for fname, (argtypes, restype) in sigs.items():
        fn = getattr(lib, fname)
        fn.argtypes, fn.restype = argtypes, restype
    return lib


XKB_MOD_INVALID = 0xFFFFFFFF


@functools.lru_cache(maxsize=16)
def build_char_map(name: LayoutName) -> CharMap:
    """Compute the character -> key strokes map of an XKB layout."""
    lib = _load_libxkbcommon()
    ctx = lib.xkb_context_new(0)
    if not ctx:
        raise PlatformError("xkb_context_new failed")
    try:
        names = _RuleNames(
            None, name.model.encode() or None, name.layout.encode(), name.variant.encode() or None,
            name.options.encode() or None,
        )  # fmt: skip
        keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
        if not keymap:
            raise PlatformError(f"Unknown keyboard layout: {name}")
        try:
            return _scan_keymap(lib, keymap, name)
        finally:
            lib.xkb_keymap_unref(keymap)
    finally:
        lib.xkb_context_unref(ctx)


# Main typing block (digits, letters, punctuation, space, the ISO key next to left Shift).
# Other keys a layout may define (keypad, multimedia keys such as KEY_EURO…) are often
# ignored by applications, or depend on NumLock: used only as a last resort.
MAIN_BLOCK_KEYS = frozenset(range(ecodes.KEY_1, ecodes.KEY_SPACE + 1)) - {
    ecodes.KEY_BACKSPACE, ecodes.KEY_TAB, ecodes.KEY_ENTER, ecodes.KEY_LEFTCTRL,
    ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT, ecodes.KEY_KPASTERISK, ecodes.KEY_LEFTALT,
} | {ecodes.KEY_102ND}  # fmt: skip


def _rank(stroke: KeyStroke) -> tuple[int, int, int]:
    """Lower is better: main block first, then fewer modifiers, then lower key code."""
    return (stroke.code not in MAIN_BLOCK_KEYS, len(stroke.mods), stroke.code)


def _mod_bit(lib: ctypes.CDLL, keymap: int, mod: str) -> int:
    idx = lib.xkb_keymap_mod_get_index(keymap, mod.encode())
    return 0 if idx == XKB_MOD_INVALID else 1 << idx


def _scan_keymap(lib: ctypes.CDLL, keymap: int, name: LayoutName) -> CharMap:
    shift = _mod_bit(lib, keymap, "Shift")
    level3 = _mod_bit(lib, keymap, "Mod5") | _mod_bit(lib, keymap, "LevelThree")  # AltGr

    level3_keys: list[int] = []  # keys producing AltGr (ISO_Level3_Shift)
    entries: list[tuple[int, int, str, int]] = []  # (evdev code, level, keysym name, codepoint)
    buf = ctypes.create_string_buffer(64)
    for kc in range(lib.xkb_keymap_min_keycode(keymap), lib.xkb_keymap_max_keycode(keymap) + 1):
        if not lib.xkb_keymap_num_layouts_for_key(keymap, kc):
            continue
        code = kc - XKB_EVDEV_OFFSET
        for level in range(lib.xkb_keymap_num_levels_for_key(keymap, kc, 0)):
            syms = ctypes.POINTER(ctypes.c_uint32)()
            if lib.xkb_keymap_key_get_syms_by_level(keymap, kc, 0, level, ctypes.byref(syms)) != 1:
                continue
            sym = syms[0]
            lib.xkb_keysym_get_name(sym, buf, len(buf))
            sym_name = buf.value.decode()
            if sym_name == "ISO_Level3_Shift" and level == 0:
                level3_keys.append(code)
            entries.append((kc, level, sym_name, lib.xkb_keysym_to_utf32(sym)))

    level3_key = ecodes.KEY_RIGHTALT if ecodes.KEY_RIGHTALT in level3_keys else next(iter(level3_keys), None)

    def modifiers_for(kc: int, level: int) -> tuple[int, ...] | None:
        """Cheapest modifier combination selecting ``level``, as evdev keys to hold."""
        masks = (ctypes.c_uint32 * 16)()
        n = lib.xkb_keymap_key_get_mods_for_level(keymap, kc, 0, level, masks, len(masks))
        best: tuple[int, ...] | None = None
        for mask in masks[:n]:
            if mask & ~(shift | level3):
                continue  # needs Lock, Control, LevelFive…: not typable reliably
            mods: list[int] = []
            if mask & shift:
                mods.append(ecodes.KEY_LEFTSHIFT)
            if mask & level3:
                if level3_key is None:
                    continue
                mods.append(level3_key)
            if best is None or len(mods) < len(best):
                best = tuple(mods)
        return best

    # Several keys may produce the same character: keep the most dependable one.
    best: dict[str, KeyStroke] = {}  # character or dead key name -> stroke
    for kc, level, sym_name, codepoint in entries:
        if sym_name.startswith("dead_"):
            target = sym_name
        elif codepoint and codepoint >= 0x20 and codepoint != 0x7F:  # not a control character
            target = chr(codepoint)
        else:
            continue
        mods = modifiers_for(kc, level)
        if mods is None:
            continue
        stroke = KeyStroke(kc - XKB_EVDEV_OFFSET, mods)
        if target not in best or _rank(stroke) < _rank(best[target]):
            best[target] = stroke
    direct = {k: v for k, v in best.items() if len(k) == 1}  # dead key names are longer
    dead = {k: v for k, v in best.items() if k not in direct}
    log.info("Keyboard layout %s: %d characters, %d dead keys", name, len(direct), len(dead))
    return CharMap(direct, dead, name)


# --- Active layout detection ----------------------------------------------------------

COSMIC_XKB_CONFIG = Path("~/.config/cosmic/com.system76.CosmicComp/v1/xkb_config")


def _first(value: str) -> str:
    """First layout of a multi-layout setting ("fr,us" -> "fr")."""
    return value.split(",")[0].strip()


def _parse_cosmic(text: str) -> LayoutName | None:
    def field(key: str) -> str:
        m = re.search(rf'\b{key}:\s*(?:Some\()?"([^"]*)"', text)
        return m.group(1) if m else ""

    layout = _first(field("layout"))
    if not layout:
        return None
    return LayoutName(layout, _first(field("variant")), field("model"), field("options"))


def _parse_localectl(text: str) -> LayoutName | None:
    values = dict(
        (k.strip(), v.strip()) for k, _, v in (line.partition(":") for line in text.splitlines()) if v
    )
    layout = _first(values.get("X11 Layout", ""))
    if not layout:
        return None
    return LayoutName(layout, _first(values.get("X11 Variant", "")), values.get("X11 Model", ""))


def session_layout() -> LayoutName:
    """Best guess of the session's keyboard layout (COSMIC settings, then system settings); KDE's
    and GNOME's own settings come before (:mod:`orapheo.platform.linux.layouts`)."""
    cosmic = COSMIC_XKB_CONFIG.expanduser()
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    if not {"kde", "gnome"} & set(desktops) and cosmic.is_file():  # left there by another session
        try:
            if found := _parse_cosmic(cosmic.read_text(encoding="utf-8")):
                return found
        except OSError:
            pass
    if layout := os.environ.get("XKB_DEFAULT_LAYOUT"):
        return LayoutName(_first(layout), _first(os.environ.get("XKB_DEFAULT_VARIANT", "")))
    try:
        out = subprocess.run(["localectl", "status"], capture_output=True, text=True, timeout=5, check=False)
        if found := _parse_localectl(out.stdout):
            return found
    except (OSError, subprocess.SubprocessError):
        pass
    log.warning("Keyboard layout not detected, assuming 'us' (set [injection] xkb_layout)")
    return LayoutName()
