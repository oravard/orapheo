"""Commands without the name (« plus bas », « plus haut »): a few words said **alone**, with
silence before and after, recognized without the assistant's name and without the model.

The difficulty is not telling the words apart (a closed list, compared with what Whisper heard)
but not taking an ordinary conversation for a command: only a short utterance with a clear
silence on both sides is transcribed, and only a transcription made of nothing but one of the
phrases counts.

``[wake] bare_commands = "on"``: the command's keys are pressed in the window in front (« plus
bas »: Page suivante), also as a follow-up of an answer, where the words would otherwise go to
the model as a request. ``"observe"`` (the first stage, kept for measurements): the commands
heard are only noted in the wake trace (``orapheo journal --stats``). Measured on 21 December
2026 (about 7 hours of standby on two computers, conversations and television in the room): no
false alarm.

The words are the language's (``LanguageRules.bare_commands``) unless the user chose others
(``[wake.bare_phrases]``, :func:`user_commands`). A command Whisper misspells may still be
recognized by its sound (wake/bare_voice.py).
"""

from __future__ import annotations

import collections
from collections.abc import Mapping
from dataclasses import dataclass, replace

import numpy as np

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.wake.names import tokens
from orapheo.wake.vad import FRAME

FRAME_S = FRAME / SAMPLE_RATE


@dataclass
class BareOptions:
    before_s: float = 0.6  # silence needed before the words...
    after_s: float = 0.6  # ... and after them
    max_s: float = 1.2  # longer speech is not a command
    min_s: float = 0.15  # shorter: a click, a cough
    pad_s: float = 0.3  # audio kept before the speech start (the first syllable)


class IsolatedUtterance:
    """Finds the short utterances said alone. Fed frame by frame with whether it is speech and
    the listening's state (``None``: not listened to for these commands: a request being
    captured, a question awaiting its answer…); :meth:`push` returns the utterance's audio once
    the silence after it is long enough."""

    def __init__(self, options: BareOptions | None = None) -> None:
        self.options = options or BareOptions()
        self._pre: collections.deque[np.ndarray] = collections.deque(
            maxlen=max(1, round(self.options.pad_s / FRAME_S))
        )
        self.reset()

    def reset(self) -> None:
        """Something else was heard (the assistant speaking, a key): no silence before."""
        self._quiet = 0.0  # silence since the last speech
        self._frames: list[np.ndarray] | None = None
        self._span = 0.0  # first to last speech frame of the utterance
        self._tail = 0.0  # silence since its last speech frame
        self._energy: list[float] = []  # of its speech frames
        self.state: str | None = None  # the listening's state at its start
        self.speech_s = 0.0
        self.level_db: float | None = None
        self._pre.clear()

    @property
    def pending(self) -> bool:
        """An utterance said alone may be under way (its words, or the silence after them)."""
        return self._frames is not None

    def push(self, frame: np.ndarray, speaking: bool, state: str | None) -> np.ndarray | None:
        o = self.options
        if self._frames is not None and state is None:  # (the name heard meanwhile…)
            self._frames = None
        if speaking:
            if self._frames is None:
                if self._quiet >= o.before_s and state is not None:
                    self._frames, self._span, self._tail = [*self._pre, frame], FRAME_S, 0.0
                    self._energy = [float(np.mean(frame**2))]
                    self.state = state
            else:
                self._frames.append(frame)
                self._energy.append(float(np.mean(frame**2)))
                self._span += self._tail + FRAME_S
                self._tail = 0.0
                if self._span > o.max_s:
                    self._frames = None  # a sentence: not a command
            self._quiet = 0.0
            self._pre.clear()
            return None
        self._quiet += FRAME_S
        self._pre.append(frame)
        if self._frames is None:
            return None
        self._frames.append(frame)
        self._tail += FRAME_S
        if self._tail < o.after_s:
            return None
        frames, self._frames = self._frames, None
        if self._span < o.min_s:
            return None
        self.speech_s = self._span
        self.level_db = 10.0 * float(np.log10(np.mean(self._energy) + 1e-12))
        return np.concatenate(frames)


def user_commands(commands: tuple, phrases: Mapping[str, object]) -> tuple:
    """``commands`` with the user's own words: ``phrases`` gives, per command (its keys), the
    phrases replacing the language's; none: the language's are kept."""
    out = []
    for command in commands:
        own = phrases.get(command.keys) or ()
        if isinstance(own, str):  # (written by hand in config.toml)
            own = own.split(",")
        own = tuple(p for p in (" ".join(str(p).split()) for p in own) if tokens(p))
        out.append(replace(command, phrases=own) if own else command)
    return tuple(out)


def bare_command(text: str, commands) -> object | None:
    """The command (``LanguageRules.bare_commands``) that ``text`` is entirely made of, case,
    accents and punctuation ignored; None otherwise (« plus bas, voilà » is not one)."""
    words = tokens(text)
    if not words:
        return None
    for command in commands:
        if any(words == tokens(p) for p in command.phrases):
            return command
    return None
