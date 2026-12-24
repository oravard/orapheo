"""The keyboard layouts chosen on the desktop: which one is in use, and going to another one.

A user may have several (« fr » and « us ») and change at any time: the keys to press are not the
same. And a character may be missing from the one in use (« é » in « us ») while another has it:
KWin and Mutter take no typed character from a program (wtype), only keys, so the text is typed
with that other layout, then the user's comes back.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable

from evdev import ecodes

from orapheo.platform.base import PlatformError
from orapheo.platform.linux import gnome_keyboard, kde_keyboard
from orapheo.platform.linux.gnome_tray import is_gnome
from orapheo.platform.linux.kwin_windows import is_kde
from orapheo.platform.linux.xkb import CharMap, LayoutName, build_char_map, session_layout

Emit = Callable[[int, int], None]  # a key of the virtual keyboard: its code, 1 down or 0 up

SETTLE_S = 0.05  # for the keys pressed before to be read, and for the new layout to be in place
CHANGE_TIMEOUT_S = 0.6


class DesktopLayouts(ABC):
    keys: frozenset[int] = frozenset()  # that the virtual keyboard needs for :meth:`use`

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self.names: list[LayoutName] = []  # as last read
        self._session: LayoutName | None = None
        self._sleep = sleep

    @abstractmethod
    def in_use(self) -> LayoutName | None:
        """The layout in use now, None when the desktop's settings name none."""

    @abstractmethod
    def use(self, name: LayoutName, emit: Emit) -> bool:
        """Go to another layout of :attr:`names`; False when it is not in use after that."""

    def current(self) -> CharMap:
        name = self.in_use()
        if name is None:
            self._session = self._session or session_layout()  # fixed for the session: asked once
            name = self._session
        return build_char_map(name)

    def better_for(self, text: str, current: CharMap) -> CharMap | None:
        """Another chosen layout, that lacks fewer characters of ``text``."""
        best, fewest = None, len(current.missing(text))
        for name in self.names:
            if not fewest:
                break
            if name == current.layout:
                continue
            try:
                char_map = build_char_map(name)
            except PlatformError:  # unknown to this libxkbcommon
                continue
            if (count := len(char_map.missing(text))) < fewest:
                best, fewest = char_map, count
        return best


class KdeLayouts(DesktopLayouts):
    def in_use(self) -> LayoutName | None:
        pairs, options = kde_keyboard.chosen_layouts()
        self.names = [LayoutName(layout, variant, options=options) for layout, variant in pairs]
        if not self.names:
            return None
        index = kde_keyboard.layout_in_use() if len(self.names) > 1 else 0
        return self.names[index if index < len(self.names) else 0]

    def use(self, name: LayoutName, emit: Emit) -> bool:
        self._sleep(SETTLE_S)
        done = kde_keyboard.use_layout(self.names.index(name))
        self._sleep(SETTLE_S)
        return done


class GnomeLayouts(DesktopLayouts):
    keys = frozenset({ecodes.KEY_LEFTMETA, ecodes.KEY_SPACE})

    def _read(self) -> list[LayoutName | None]:
        """By last use; None for an input method (ibus), whose layout is not known."""
        sources, options = gnome_keyboard.sources()
        found: list[LayoutName | None] = []
        for kind, name in sources:
            layout, _, variant = name.partition("+")
            found.append(LayoutName(layout, variant, options=options) if kind == "xkb" else None)
        self.names = [name for name in found if name]
        return found

    def in_use(self) -> LayoutName | None:
        self._read()
        return self.names[0] if self.names else None

    def use(self, name: LayoutName, emit: Emit) -> bool:
        """Super+Space goes to the one used before, each more Space to the next by last use."""
        order = self._read()
        if name not in order or not gnome_keyboard.shortcut_is_super_space():
            return False
        if presses := order.index(name):
            emit(ecodes.KEY_LEFTMETA, 1)
            try:
                for _ in range(presses):
                    emit(ecodes.KEY_SPACE, 1)
                    emit(ecodes.KEY_SPACE, 0)
            finally:
                emit(ecodes.KEY_LEFTMETA, 0)
        until = time.monotonic() + CHANGE_TIMEOUT_S
        while self._read()[:1] != [name]:
            if time.monotonic() > until:
                return False
            self._sleep(0.01)
        self._sleep(SETTLE_S)
        return True


def desktop_layouts() -> DesktopLayouts | None:
    """None on the other desktops: the layout is read once, wtype types what it lacks."""
    if is_kde():
        return KdeLayouts()
    return GnomeLayouts() if is_gnome() else None


def detect_layout() -> LayoutName:
    """The user's keyboard layout: the desktop's settings, then the session's."""
    layouts = desktop_layouts()
    return (layouts and layouts.in_use()) or session_layout()
