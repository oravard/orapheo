"""Push-to-talk state machine, independent of any input library.

Fed with raw key events (key code, state, timestamp), it decides when a capture
starts, finishes or must be cancelled. Two short taps in a row are a double tap (streaming
dictation from the keyboard: tap twice to start, once to stop).
"""

from __future__ import annotations

from enum import Enum, auto

KEY_UP, KEY_DOWN, KEY_REPEAT = 0, 1, 2


class PttEvent(Enum):
    START = auto()  # hotkey pressed: start capturing
    FINISH = auto()  # hotkey released after a long enough hold: process the capture
    CANCEL = auto()  # too short, or another key pressed meanwhile: discard the capture
    DOUBLE_TAP = auto()  # second short tap soon after a first one: discard the capture too


class PushToTalkFilter:
    def __init__(self, key: int, min_hold_s: float = 0.3, double_tap_s: float = 0.4) -> None:
        """``double_tap_s``: longest time between the first tap's release and the second press."""
        self.key = key
        self.min_hold_s = min_hold_s
        self.double_tap_s = double_tap_s
        self._pressed_at: float | None = None  # set while a capture is active
        self._aborted = False  # hotkey still held, but the capture was cancelled
        self._tapped_at: float | None = None  # release of a first short tap
        self._second = False  # the press under way may complete a double tap

    @property
    def active(self) -> bool:
        return self._pressed_at is not None

    def feed(self, code: int, state: int, timestamp: float) -> PttEvent | None:
        if state == KEY_REPEAT:
            return None
        if code == self.key:
            if state == KEY_DOWN and not self.active and not self._aborted:
                tapped_at, self._tapped_at = self._tapped_at, None
                self._second = tapped_at is not None and timestamp - tapped_at <= self.double_tap_s
                self._pressed_at = timestamp
                return PttEvent.START
            if state == KEY_UP:
                pressed_at, self._pressed_at, self._aborted = self._pressed_at, None, False
                second, self._second = self._second, False
                if pressed_at is None:
                    return None
                if timestamp - pressed_at >= self.min_hold_s:
                    return PttEvent.FINISH
                if second:
                    return PttEvent.DOUBLE_TAP
                self._tapped_at = timestamp
                return PttEvent.CANCEL
            return None
        if state == KEY_DOWN:
            self._tapped_at = None  # a key between two taps: not a double tap
            # Another key pressed while the hotkey is held: it was a shortcut (e.g. Ctrl+C).
            if self.active:
                self._pressed_at = None
                self._aborted = True
                self._second = False
                return PttEvent.CANCEL
        return None
