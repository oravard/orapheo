"""Platform abstraction: global hotkey and text injection.

The core only depends on these interfaces; each OS provides its implementations.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable


class PlatformError(RuntimeError):
    """A platform mechanism is unavailable (missing tool, missing permission…)."""


Callback = Callable[[], None]


class HotkeyBackend(ABC):
    """Push-to-talk hotkey.

    ``on_start`` fires when the key goes down, ``on_finish`` when it is released after
    being held long enough, ``on_cancel`` when the press turns out to be accidental
    (too short) or part of a shortcut (another key pressed meanwhile). ``on_double_tap``
    replaces ``on_cancel`` for a second short tap right after a first one (without it,
    ``on_cancel`` is called). Callbacks run on the backend's own thread.
    """

    @abstractmethod
    def start(
        self,
        on_start: Callback,
        on_finish: Callback,
        on_cancel: Callback,
        on_double_tap: Callback | None = None,
        on_other_key: Callback | None = None,
    ) -> None:
        """Start listening in the background (non-blocking). ``on_other_key``: the user pressed
        a key that is neither the hotkey nor a modifier (the text cursor may have moved)."""

    @abstractmethod
    def stop(self) -> None:
        """Stop listening and release devices."""


class TextInjector(ABC):
    """Types text into the focused application as if typed on the keyboard."""

    @abstractmethod
    def type_text(self, text: str) -> None: ...

    def delete_backward(self, count: int) -> None:
        """Erase ``count`` characters before the cursor (Backspace)."""
        raise PlatformError(f"{type(self).__name__} cannot erase text")
