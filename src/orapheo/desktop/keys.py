"""Keys pressed and text typed in the window in front, for the assistant's actions.

Through the kernel virtual keyboard (uinput), as dictation does: applications receive ordinary
key presses, modifiers included, translated with the user's layout. wtype is only a fallback:
under COSMIC its modifiers are ignored (« ctrl+a » arrives as « a »).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading

from orapheo.userdirs import normalize

log = logging.getLogger(__name__)

MODIFIERS = {
    "ctrl": "ctrl", "control": "ctrl", "controle": "ctrl", "ctl": "ctrl",
    "alt": "alt", "maj": "shift", "majuscule": "shift", "shift": "shift",
    "super": "logo", "logo": "logo", "windows": "logo", "meta": "logo",
    "altgr": "altgr",
}  # fmt: skip
KEYS = {
    "entree": "Return", "enter": "Return", "return": "Return", "valider": "Return",
    "echap": "Escape", "echappement": "Escape", "escape": "Escape", "esc": "Escape",
    "tab": "Tab", "tabulation": "Tab",
    "espace": "space", "space": "space",
    "backspace": "BackSpace", "effacer": "BackSpace",
    "suppr": "Delete", "supprimer": "Delete", "delete": "Delete", "del": "Delete",
    "haut": "Up", "up": "Up", "bas": "Down", "down": "Down",
    "gauche": "Left", "left": "Left", "droite": "Right", "right": "Right",
    "debut": "Home", "home": "Home", "fin": "End", "end": "End",
    "pagedown": "Next", "pageup": "Prior",
    "inser": "Insert", "insert": "Insert",
}  # fmt: skip
MULTI_WORD = {"retour arriere": "backspace", "page suivante": "pagedown", "page precedente": "pageup",
              "page down": "pagedown", "page up": "pageup"}  # fmt: skip
FUNCTION = re.compile(r"^f([1-9]|1[0-2])$")

Combo = tuple[list[str], str]  # (modifiers, key symbol)


class KeyNameError(ValueError):
    """A key name not understood."""


def parse(keys: str) -> list[Combo]:
    """« ctrl+s », « Tab Tab Entrée », « Ctrl + Maj + T » → [(modifiers, key symbol)…]."""
    text = re.sub(r"\s*\+\s*", "+", normalize(keys).strip())
    for words, name in MULTI_WORD.items():
        text = text.replace(words, name)
    combos = []
    for combo in re.split(r"[\s,;]+", text):
        if not combo:
            continue
        *mods, key = combo.split("+")
        modifiers = []
        for mod in mods:
            if mod not in MODIFIERS:
                raise KeyNameError(f"touche de modification inconnue : « {mod} »")
            modifiers.append(MODIFIERS[mod])
        combos.append((modifiers, _symbol(key)))
    if not combos:
        raise KeyNameError("aucune touche")
    return combos


def _symbol(key: str) -> str:
    if key in KEYS:
        return KEYS[key]
    if FUNCTION.match(key):
        return key.upper()
    if len(key) == 1:
        return key
    raise KeyNameError(f"touche inconnue : « {key} »")


# --- backends -------------------------------------------------------------------------------------


class VirtualKeyboard:
    """The kernel virtual keyboard, created on first use and kept (the compositor takes a
    moment to adopt a new device)."""

    def __init__(self) -> None:
        from evdev import ecodes

        from orapheo.platform.linux import uinput
        from orapheo.platform.linux.layouts import desktop_layouts, detect_layout
        from orapheo.platform.linux.wtype import WtypeInjector
        from orapheo.platform.linux.xkb import build_char_map

        self.ecodes = ecodes
        self.named = {
            "Return": ecodes.KEY_ENTER, "Escape": ecodes.KEY_ESC, "Tab": ecodes.KEY_TAB,
            "space": ecodes.KEY_SPACE, "BackSpace": ecodes.KEY_BACKSPACE, "Delete": ecodes.KEY_DELETE,
            "Up": ecodes.KEY_UP, "Down": ecodes.KEY_DOWN, "Left": ecodes.KEY_LEFT, "Right": ecodes.KEY_RIGHT,
            "Home": ecodes.KEY_HOME, "End": ecodes.KEY_END, "Next": ecodes.KEY_PAGEDOWN,
            "Prior": ecodes.KEY_PAGEUP, "Insert": ecodes.KEY_INSERT,
            **{f"F{i}": getattr(ecodes, f"KEY_F{i}") for i in range(1, 13)},
        }  # fmt: skip
        self.modifiers = {"ctrl": ecodes.KEY_LEFTCTRL, "shift": ecodes.KEY_LEFTSHIFT,
                          "alt": ecodes.KEY_LEFTALT, "logo": ecodes.KEY_LEFTMETA,
                          "altgr": ecodes.KEY_RIGHTALT}  # fmt: skip
        extra = set(self.named.values()) | set(self.modifiers.values())
        layouts = desktop_layouts()
        try:
            fallback = None if layouts else WtypeInjector()  # refused by KWin and Mutter
        except Exception:
            fallback = None
        self.injector = uinput.UInputInjector(
            build_char_map(detect_layout()),
            key_delay_s=0.002,
            fallback=fallback,
            layouts=layouts,
            device_factory=lambda codes: uinput._create_device(codes | extra),
        )

    def press(self, combos: list[Combo]) -> None:
        from orapheo.platform.linux.xkb import KeyStroke

        self.injector.refresh_layout()
        strokes = []
        for modifiers, symbol in combos:
            mods = tuple(self.modifiers[m] for m in modifiers)
            if symbol in self.named:
                strokes.append(KeyStroke(self.named[symbol], mods))
                continue
            found = self.injector.char_map.strokes_for(symbol)
            if not found:
                raise KeyNameError(f"touche absente de la disposition du clavier : « {symbol} »")
            strokes.append(KeyStroke(found[-1].code, mods + found[-1].mods))
        self.injector.press_strokes(strokes)

    def type_text(self, text: str) -> None:
        self.injector.type_text(text)


class Wtype:
    """Fallback without /dev/uinput: modifiers may be ignored by the compositor."""

    def press(self, combos: list[Combo]) -> None:
        args = ["wtype"]
        for modifiers, symbol in combos:
            for mod in modifiers:
                args += ["-M", mod]
            args += ["-k", symbol]
            for mod in reversed(modifiers):
                args += ["-m", mod]
        _run(args)

    def type_text(self, text: str) -> None:
        _run(["wtype", "--", text])


def _run(args: list[str]) -> None:
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(f"wtype : {result.stderr.strip() or result.returncode}")


_backend_lock = threading.Lock()
_keyboard: VirtualKeyboard | Wtype | None = None


def _uinput_writable() -> bool:
    return os.access("/dev/uinput", os.W_OK)


def available() -> bool:
    return os.name == "nt" or _uinput_writable() or shutil.which("wtype") is not None


def _backend() -> VirtualKeyboard | Wtype:
    global _keyboard
    with _backend_lock:
        if _keyboard is None and os.name == "nt":
            from orapheo.platform.windows.keypress import WindowsKeys

            _keyboard = WindowsKeys()
        if _keyboard is None:
            if _uinput_writable():
                try:
                    _keyboard = VirtualKeyboard()
                except Exception as exc:
                    log.warning("Virtual keyboard unavailable, wtype used: %s", exc)
            if _keyboard is None:
                if not shutil.which("wtype"):
                    raise RuntimeError("ni clavier virtuel (/dev/uinput) ni wtype pour envoyer des touches")
                _keyboard = Wtype()
        return _keyboard


def press(keys: str) -> None:
    """Press the keys, in order, in the window in front."""
    _backend().press(parse(keys))


def type_text(text: str) -> None:
    """Type text in the focused field of the window in front."""
    _backend().type_text(text)
