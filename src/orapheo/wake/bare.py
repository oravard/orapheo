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

Speed: Whisper does not wait for the end of the silence. The words are transcribed in the
background from ``early_s`` of silence on (:class:`EarlyTranscription`), and a command is done
from ``act_s`` on, as soon as it is written; speech going on meanwhile makes the transcription
void. Only an utterance that is no command waits for the whole ``after_s``. Measured on 41
commands of the user's (21 to 25 December 2026): 39 recognized with 0.2 s of silence, as many as
with 0.6 s; no other utterance taken for a command.

The words are the language's (``LanguageRules.bare_commands``) unless the user chose others
(``[wake.bare_phrases]``, :func:`user_commands`). A command Whisper misspells may still be
recognized by its sound (wake/bare_voice.py).
"""

from __future__ import annotations

import collections
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import numpy as np

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.wake.names import tokens
from orapheo.wake.vad import FRAME

FRAME_S = FRAME / SAMPLE_RATE

# Whisper's first look (``transcribe_brief``): 15 s of its 30 s window, 5 times quicker on an RTX
# 2050; 32 of the 41 commands are written well (20 s: 34; 10 s: 27; 5 s and less: 3 at most).
SHORT_WINDOW_S = 15.0


@dataclass
class BareOptions:
    before_s: float = 0.6  # silence needed before the words...
    after_s: float = 0.6  # ... and after them
    early_s: float = 0.2  # after this much of it, the words are transcribed in the background...
    act_s: float = 0.3  # ... and after this much, a command written is done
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
        self.words = 0  # changes with every frame of speech: what a transcription was made of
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
        self.done = False  # the utterance was a command, already done (listener)
        self.words += 1
        self._pre.clear()

    @property
    def pending(self) -> bool:
        """An utterance said alone may be under way (its words, or the silence after them)."""
        return self._frames is not None

    @property
    def silence_s(self) -> float:
        """The silence since the last words of the utterance under way."""
        return self._tail

    def quiet_for(self, seconds: float) -> bool:
        """Words said alone so far, followed by this much silence."""
        return self._frames is not None and self._span >= self.options.min_s and self._tail >= seconds

    def so_far(self) -> np.ndarray:
        """The utterance under way (``speech_s`` and ``level_db`` are then its own)."""
        self._measure()
        return np.concatenate(self._frames)

    def _measure(self) -> None:
        self.speech_s = self._span
        self.level_db = 10.0 * float(np.log10(np.mean(self._energy) + 1e-12))

    def push(self, frame: np.ndarray, speaking: bool, state: str | None) -> np.ndarray | None:
        o = self.options
        if self._frames is not None and state is None:  # (the name heard meanwhile…)
            self._frames, self.done = None, False
        if speaking:
            self.words += 1
            before_s = o.before_s
            if self.done:  # « plus bas… plus bas »: the next one may come at once
                self._frames, self.done, before_s = None, False, o.act_s
            if self._frames is None:
                if self._quiet >= before_s and state is not None:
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
        self._measure()
        return np.concatenate(frames)


@dataclass
class Heard:
    """What Whisper wrote for an utterance."""

    text: str
    details: dict  # its scores, for the wake trace


def transcribed(bare: Callable[..., str], audio: np.ndarray, wanted: Callable[[], bool]) -> Heard:
    """``bare`` (the listener's) on ``audio``, its scores and the time it took."""
    start = time.monotonic()
    text = bare(audio, wanted)
    details = dict(getattr(bare, "details", None) or {})
    return Heard(text, {**details, "stt_s": round(time.monotonic() - start, 2)})


def in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="bare-command", daemon=True).start()


class EarlyTranscription:
    """The transcription started before the silence is over, one at a time. Used on the
    listening thread, which goes on meanwhile. ``key``: the words it was made of
    (``IsolatedUtterance.words``)."""

    def __init__(self, run: Callable[[Callable[[], None]], None] = in_background) -> None:
        self._run = run
        self._ended = threading.Event()
        self._ended.set()
        self.key: int | None = None
        self._heard: Heard | None = None
        self._error: Exception | None = None

    @property
    def running(self) -> bool:
        return not self._ended.is_set()

    def start(self, key: int, transcribe: Callable[[], Heard]) -> None:
        self.wait()
        self.key, self._heard, self._error = key, None, None
        self._ended.clear()

        def work() -> None:
            try:
                self._heard = transcribe()
            except Exception as exc:
                self._error = exc
            finally:
                self._ended.set()

        self._run(work)

    def wait(self) -> None:
        self._ended.wait()

    def result(self, key: int) -> Heard | None:
        """What was written for these words, waited for; None if they were not transcribed."""
        if self.key != key:
            return None
        self.wait()
        if self._error is not None:
            raise self._error
        return self._heard


def without_repeats(text: str) -> str:
    """« Plus bas. Plus bas. Plus bas. » (Whisper on a window cut short) → « plus bas »."""
    words = tokens(text)
    for n in range(1, len(words) // 2 + 1):
        if all(word == words[i % n] for i, word in enumerate(words)) and len(words) % n == 0:
            return " ".join(words[:n])
    return text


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


def _spelling(text: str) -> list[str]:
    return [w[:-1] if len(w) >= 4 and w.endswith("s") else w for w in tokens(text)]


def bare_command(text: str, commands) -> object | None:
    """The command (``LanguageRules.bare_commands``) that ``text`` is entirely made of, case,
    accents and punctuation ignored; None otherwise (« plus bas, voilà » is not one). A silent
    final « s » does not count: Whisper writes « descend » for « descends »."""
    words = _spelling(text)
    if not words:
        return None
    for command in commands:
        if any(words == _spelling(p) for p in command.phrases):
            return command
    return None
