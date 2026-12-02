"""Push-to-talk state machine, independent of any input library.

Fed with raw key events (key code, state, timestamp), it decides when a capture
starts, finishes or must be cancelled.
"""

from __future__ import annotations

from enum import Enum, auto

KEY_UP, KEY_DOWN, KEY_REPEAT = 0, 1, 2


class PttEvent(Enum):
    START = auto()  # hotkey pressed: start capturing
    FINISH = auto()  # hotkey released after a long enough hold: process the capture
    CANCEL = auto()  # too short, or another key pressed meanwhile: discard the capture


class PushToTalkFilter:
    def __init__(self, key: int, min_hold_s: float = 0.3) -> None:
        self.key = key
        self.min_hold_s = min_hold_s
        self._pressed_at: float | None = None  # set while a capture is active
        self._aborted = False  # hotkey still held, but the capture was cancelled

    @property
    def active(self) -> bool:
        return self._pressed_at is not None

    def feed(self, code: int, state: int, timestamp: float) -> PttEvent | None:
        if state == KEY_REPEAT:
            return None
        if code == self.key:
            if state == KEY_DOWN and not self.active and not self._aborted:
                self._pressed_at = timestamp
                return PttEvent.START
            if state == KEY_UP:
                pressed_at, self._pressed_at, self._aborted = self._pressed_at, None, False
                if pressed_at is None:
                    return None
                return PttEvent.FINISH if timestamp - pressed_at >= self.min_hold_s else PttEvent.CANCEL
            return None
        # Another key pressed while the hotkey is held: it was a shortcut (e.g. Ctrl+C).
        if state == KEY_DOWN and self.active:
            self._pressed_at = None
            self._aborted = True
            return PttEvent.CANCEL
        return None
