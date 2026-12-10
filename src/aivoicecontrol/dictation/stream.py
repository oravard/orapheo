"""Streaming dictation, hands-free: the text typed while speaking, by whole sentences.

Started by « Jason, dictée » (or « prends note »…), ended by « Jason, c'est fini »; spike 4.5
in spikes/REPORT.md, decisions in PLAN.md (7 December 2026).

- **The audio buffer is the sentence being said**: it starts at the pause before the first
  word not typed yet. At each pause (0.5 s of silence), Whisper transcribes it whole and the
  words waiting to be typed are replaced. A word said alone after a pause (« …de milieu de
  gamme [pause] point ») is thus heard with its sentence. The words already typed that the
  buffer still holds are skipped by aligning the text: Whisper's word times drift.
- **Sliding passes** only after 8 s of speech without a pause: every second, the words two
  successive passes agree on are stable and may be typed (LocalAgreement-2, as in
  whisper_streaming, ÚFAL). People dictate by sentences separated by pauses: they rarely run.
- **Typed by whole sentences**: up to the last sentence end (the dictation's own formatter says
  where: its text ends with . ? ! … or a new line), confirmed by 2 more words or 1 s of
  silence (« à la ligne » then « d'arrivée »). A pause inside a sentence types nothing. A
  sentence filling 20 s of buffer (Whisper hears 30 s at most) may go at a comma.
- **Commands after the name**, found in the transcription itself: « Jason, c'est fini » ends
  the dictation, « Jason, laisse tomber » ends it and drops the sentence not typed yet,
  « Jason, efface la dernière phrase », « Jason, annule »… edit it. The name must start a
  sentence or follow a pause; any other « Jason, … » is a real person's name, typed.
- Whisper's prompt: the dictation style, then the text typed before the buffer (never the
  words it is about to hear: it skips them). Without the style once some text was typed,
  Whisper dropped spoken punctuation (« virgule », « point ») and copied words into a list.

Fed frame by frame on the listening thread; transcription passes run there too (about 0.3 s
on the graphics card: the audio waits in the listener's queue meanwhile). Durations are
counted in audio time.

From the keyboard (a double tap on the dictation key, a tap to stop), :class:`StreamFeeder`
plays the listener's part: the microphone's audio, in frames with Silero's probability, on
its own thread, hands-free mode on or off.
"""

from __future__ import annotations

import difflib
import logging
import queue
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

import numpy as np

from aivoicecontrol.audio.wav import SAMPLE_RATE, StreamResampler
from aivoicecontrol.wake.names import starts_with_name, tokens
from aivoicecontrol.wake.vad import FRAME

if TYPE_CHECKING:
    from aivoicecontrol.dictation.postprocess import DictationFormatter
    from aivoicecontrol.dictation.trace import StreamTrace
    from aivoicecontrol.i18n import LanguageRules
    from aivoicecontrol.platform.base import TextInjector

log = logging.getLogger(__name__)

FRAME_S = FRAME / SAMPLE_RATE
_SPACES = " \u00a0\u202f"
_SENTENCE_END = ".?!…\n"
# The name after a pause this long starts a command even inside a sentence (« je serai en
# retard [pause] Jason, laisse tomber »); without a pause or a sentence end: a real person.
PAUSE_BEFORE_NAME_S = 0.3
# A command said again because the first attempt was not recognized (« j'arrête vis fin de
# dictée », then « Jarvis, fin de dictée »): the attempt is not typed when what precedes the
# command's words sounds like the name (this similarity), is a short piece (« j' » of « j'efface »
# for « Jason, efface ») or is nothing (the name lost by Whisper).
RETRY_NAME_SIMILARITY = 0.6
RETRY_MAX_EXTRA = 3  # tokens before the command's words in a failed attempt
# Silence after the last word dealt with: the buffer keeps only this much of it (a long
# silence made Whisper invent « 1 … » on 38 s of nearly mute audio, 10 December 2026).
SILENCE_KEPT_S = 3.0
# A word of a pass starting this soon after a word already dealt with is that word heard again
# (not aligned on the text: Whisper wrote it differently). Starts only: Whisper stretches a
# word's end over the pause after it.
HEARD_AGAIN_S = 0.5

# Whisper on a buffer: [(word with its leading space, start, end)], times in the buffer.
Transcribe = Callable[[np.ndarray, "str | None"], list[tuple[str, float, float]]]


class DictationEnd(Enum):
    FINISHED = "finished"  # « Jason, c'est fini »
    CANCELLED = "cancelled"  # « Jason, laisse tomber »: the sentence not typed yet is dropped
    IDLE = "idle"  # nobody spoke for a while
    KEY = "key"  # a key was pressed: it comes first
    STOPPED = "stopped"  # listening stopped (pause, hands-free mode off, application quit)


@dataclass
class StreamOptions:
    pause_s: float = 0.5  # silence after which the sentence is transcribed
    slide_after_s: float = 8.0  # speech without a pause this long: sliding passes...
    slide_every_s: float = 1.0  # ... this often
    hold_words: int = 2  # words confirming a sentence end (« à la ligne » + « d'arrivée »)...
    hold_pause_s: float = 1.0  # ... or this much silence
    long_s: float = 20.0  # a sentence filling this much buffer may go at a comma
    max_s: float = 28.0  # a buffer this long is typed whole (Whisper hears 30 s)
    idle_s: float = 120.0  # nobody spoke this long: the dictation ends (0: never)
    threshold: float = 0.5  # Silero probability starting speech...
    neg_threshold: float = 0.35  # ... and ending it
    prompt_chars: int = 200  # typed text given as prompt
    min_pass_s: float = 0.3  # a shorter buffer is not transcribed


@dataclass
class Word:
    text: str  # as Whisper wrote it, with its leading space
    start: float  # seconds, in the dictation's audio time
    end: float

    @property
    def key(self) -> str:
        """For comparing passes: lowercase, no accents, no punctuation."""
        text = unicodedata.normalize("NFKD", self.text.lower().replace("’", "'"))
        return re.sub(r"[^\w']", "", "".join(c for c in text if not unicodedata.combining(c)))


def join(words: list[Word]) -> str:
    return "".join(w.text for w in words).strip()


def drop_loops(words: list[Word], max_n: int = 8) -> list[Word]:
    """A run of words repeated three times or more in a row is kept once (Whisper's loops:
    « tiret le plan de la ligne » thirty times, spike 4.5); a single word, five times (« non,
    non, non » is said)."""
    keys = [w.key for w in words]
    i = 0
    while i < len(keys):
        for n in range(1, max_n + 1):
            k = 1
            while len(keys[i : i + n]) == n and keys[i + k * n : i + (k + 1) * n] == keys[i : i + n]:
                k += 1
            if k >= (3 if n > 1 else 5):
                del words[i + n : i + k * n], keys[i + n : i + k * n]
                break
        i += 1
    return words


@dataclass
class _Command:
    words: list[str]  # folded tokens of the phrase
    kind: str  # "end", "cancel", "edit", "help"
    phrase: str  # given to the formatter ("edit")


@dataclass
class _Found:
    start: int  # index of the name in the pending words
    stop: int  # index after the command
    command: _Command
    help: Any = None  # the help asked (help.HelpRequest), for « help »


@dataclass
class Piece:
    """A piece typed in the focused window."""

    text: str  # typed (after the backspaces), without the space left for the next words
    raw: str  # Whisper's words
    backspaces: int = 0
    message: str = ""  # command applied
    typed: str | None = None  # exactly what was typed, that space included (the backspaces count it)


@dataclass
class _State:
    pending: list[Word] = field(default_factory=list)  # heard, not typed yet (replaced each pass)
    stable: int = 0  # the first ``stable`` pending words may be typed
    version: int = 0  # bumped when ``pending`` changes


class StreamingDictation:
    def __init__(
        self,
        transcribe: Transcribe,
        formatter: DictationFormatter,
        injector: TextInjector,
        rules: LanguageRules,
        name: str,
        *,
        on_typed: Callable[[Piece], None] = lambda piece: None,
        on_end: Callable[[DictationEnd], None] = lambda reason: None,
        options: StreamOptions | None = None,
        trace: StreamTrace | None = None,
        help: Callable[[str], Any] | None = None,
        on_help: Callable[[Any], None] = lambda request: None,
    ) -> None:
        """``trace``: a diagnostic recording of the dictation (dictation/trace.py). ``help``:
        the help asked by a sentence starting with the name (« Jason, comment j'efface un
        mot ? »), None if it asks none; such a sentence is not typed, and goes to ``on_help``."""
        self.transcribe = transcribe
        self.formatter = formatter
        self.injector = injector
        self.name = name
        self.on_typed = on_typed
        self.on_end = on_end
        self.options = options or StreamOptions()
        self.trace = trace
        self.help = help
        self.on_help = on_help
        self._at_pause = False  # a pause pass: the last word heard ends the sentence
        self.done = False
        self._commands = _commands(rules)
        self._time = 0.0
        self._frames: list[np.ndarray] = []  # the buffer's audio, from ``_buf_start``
        self._buf_start = 0.0
        self._buf_heard = 0  # index in ``_heard`` of the first word in the buffer
        self._heard: list[Word] = []  # words dealt with: typed, commands, dropped
        self._typed_raw: list[str] = []  # typed words, for the prompt
        self._pauses: list[tuple[float, int]] = []  # (pause, words heard before it)
        self._s = _State()
        self._speaking = False
        self._last_speech = -1.0  # end of the last speech frame
        self._finalized = -1.0  # speech end already transcribed at a pause
        self._seg_start = 0.0  # end of the last pause
        self._last_pass = -1e9
        self._prev: list[str] = []  # last sliding pass: pending keys, for the agreement
        self._checked: tuple[int, bool] | None = None  # typing already decided for this state

    # --- audio ---------------------------------------------------------------------------

    def feed(self, frame: np.ndarray, prob: float) -> None:
        """One 32 ms frame of 16 kHz audio and Silero's speech probability for it."""
        if self.done:
            return
        o = self.options
        self._time += FRAME_S
        self._frames.append(frame)
        if self.trace is not None:
            self.trace.frame(frame, prob)
        self._speaking = prob >= (o.neg_threshold if self._speaking else o.threshold)
        if self._speaking:
            self._last_speech = self._time
        silence = self._time - self._last_speech if self._last_speech >= 0 else self._time
        new = self._last_speech > max(self._seg_start, self._finalized)
        if new and silence >= o.pause_s:
            self._pause_pass()
        elif new and self._time - self._buf_start > o.max_s:
            log.info("Sentence of %.0f s without a pause: typed whole", self._time - self._buf_start)
            self._pause_pass()
            if not self.done and self._s.pending:
                self._type_words(len(self._s.pending))
        elif (
            new
            and self._time - self._seg_start >= o.slide_after_s
            and self._time - self._last_pass >= o.slide_every_s
        ):
            self._slide_pass()
        if self.done:
            return
        self._type(silence)
        if not self._s.pending and silence > SILENCE_KEPT_S and self._last_speech <= self._finalized:
            self._drop_silence()
        if o.idle_s > 0 and silence >= o.idle_s:
            self.finish(DictationEnd.IDLE)

    def finish(self, reason: DictationEnd, *, flush: bool = True) -> None:
        """End the dictation: what was said and not typed yet is typed (dropped when cancelled,
        or without ``flush``: after « Jason, c'est fini », nothing more is dictation)."""
        if self.done:
            return
        if reason is not DictationEnd.CANCELLED and flush:
            if self._last_speech > max(self._seg_start, self._finalized):
                self._pause_pass()  # may itself end the dictation (« Jason, c'est fini »)
            if self.done:
                return
            if self._s.pending:
                self._type_words(len(self._s.pending))
        self.done = True
        log.info("Dictation over (%s)", reason.value)
        self.end_trace(reason)
        self.on_end(reason)

    def end_trace(self, reason: DictationEnd) -> None:
        if self.trace is not None:
            self.trace.end(self._time, reason)

    # --- transcription passes ----------------------------------------------------------

    def _run(self, upto: float, kind: str) -> list[Word] | None:
        """The pending words heard in the buffer up to ``upto``; None if it is too short."""
        n = round((upto - self._buf_start) / FRAME_S)
        if n * FRAME_S < self.options.min_pass_s:
            return None
        audio = np.concatenate(self._frames[:n])
        self._last_pass = self._time
        prompt = self._prompt()
        try:
            found = self.transcribe(audio, prompt)
        except Exception:
            log.exception("Streaming dictation: transcription failed")
            return None
        if self.trace is not None:
            self.trace.transcribed(self._time, kind, self._buf_start, upto, prompt, found)
        words: list[Word] = []
        for text, start, end in found:
            if not text.strip():
                continue
            w = Word(text, self._buf_start + start, self._buf_start + end)
            if words and not w.key:  # « ? » alone (French spacing): part of the word before
                words[-1] = Word(words[-1].text + w.text, words[-1].start, w.end)
            else:
                words.append(w)
        words = drop_loops(words)
        return words[self._skip_heard(words) :]

    def _pause_pass(self) -> None:
        """At a pause: the sentence transcribed whole, every word stable."""
        words = self._run(self._time, "pause")
        self._finalized, self._seg_start, self._prev = self._last_speech, self._time, []
        if words is None:
            return
        self._set_pending(words, len(words))
        self._pauses.append((self._time, len(self._heard) + len(words)))
        self._at_pause = True
        try:
            self._commands_in_pending()
        finally:
            self._at_pause = False

    def _slide_pass(self) -> None:
        words = self._run(self._time, "slide")
        if words is None:
            return
        strict = self.formatter.punctuation == "auto"  # Whisper's punctuation kept: it must agree
        keys = [w.text.strip().lower() if strict else w.key for w in words]
        n = 0
        for a, b in zip(self._prev, keys, strict=False):
            if a != b:
                break
            n += 1
        self._prev = keys
        self._set_pending(words, n)
        self._commands_in_pending()

    def _skip_heard(self, words: list[Word]) -> int:
        """Index of the first word of ``words`` (the whole buffer) not dealt with yet: the words
        dealt with that the buffer still holds start it (aligned on the text, near the start:
        otherwise a « de » or a « la » further on is caught). Dealt words left after the text
        found are skipped by time only, and never for a word the buffer's start cuts: Whisper
        does not hear it again (« …comme ceci virgule » then « mais il aurait été… »: the
        « mais » was skipped for the cut « virgule », 8 December 2026)."""
        heard = self._heard[self._buf_heard :]
        if not heard:
            return 0
        done = [w.key for w in heard]
        keys = [w.key for w in words][: len(done) + 3]
        matcher = difflib.SequenceMatcher(None, done, keys, autojunk=False)
        blocks = [b for b in matcher.get_matching_blocks() if b.size]
        skip, rest = (
            (blocks[-1].b + blocks[-1].size, len(done) - blocks[-1].a - blocks[-1].size)
            if blocks
            else (0, len(done))
        )
        for word in heard[len(heard) - rest :]:
            if word.start < self._buf_start:
                continue
            if skip >= len(words) or words[skip].start > word.start + HEARD_AGAIN_S:
                break
            skip += 1
        return min(skip, len(words))

    def _drop_silence(self) -> None:
        """Every word heard is dealt with and the speaker is silent: the buffer keeps only the
        last :data:`SILENCE_KEPT_S` of audio, so the next sentence is not heard after a long
        silence (nor counted in its length)."""
        drop = len(self._frames) - round(SILENCE_KEPT_S / FRAME_S)
        if drop <= 0:
            return
        del self._frames[:drop]
        self._buf_start += drop * FRAME_S
        self._buf_heard = len(self._heard)
        self._pauses.clear()

    def _prompt(self) -> str | None:
        tail = "".join(self._typed_raw).strip()
        if len(tail) > self.options.prompt_chars:
            tail = tail[-self.options.prompt_chars :]
            tail = tail[tail.find(" ") + 1 :]
        return " ".join(p for p in (self.formatter.prompt, tail) if p) or None

    def _set_pending(self, words: list[Word], stable: int) -> None:
        self._s = _State(words, stable, self._s.version + 1)

    # --- commands after the name ---------------------------------------------------------

    def _commands_in_pending(self) -> None:
        """Run the commands found among the stable words; what comes before one is typed."""
        while not self.done and (found := self._find_command()) is not None:
            command = found.command
            before = self._s.pending[: found.start]
            if command.kind == "cancel":
                log.info("« %s »: dictation dropped (%d words not typed)", command.phrase, len(before))
                self._deal(found.stop)
                self.finish(DictationEnd.CANCELLED)
                return
            if before:
                keep = found.start if command.kind == "help" else self._before_retry(found.start, command)
                if keep < found.start:
                    log.info("« %s » said again: the first attempt is not typed", command.phrase)
                if keep:
                    self._type_words(keep)
                self._deal(found.start - keep)
                found = _Found(0, found.stop - found.start, command, found.help)
            if command.kind == "end":
                self._deal(len(self._s.pending))  # what follows the end is not dictation
                self.finish(DictationEnd.FINISHED, flush=False)
                return
            self._deal(found.stop)
            if command.kind == "help":
                log.info("Help asked during the dictation: « %s »", command.phrase)
                self.on_help(found.help)
                continue
            self._edit(command.phrase)

    def _before_retry(self, n: int, command: _Command) -> int:
        """How many of the first ``n`` pending words to type before ``command``: not a first
        attempt at the same command that ends them (see :data:`RETRY_NAME_SIMILARITY`)."""
        pending, name = self._s.pending[:n], "".join(tokens(self.name))
        keep = n
        for j in range(n - 1, -1, -1):
            said = tokens(join(pending[j:]))
            n_extra = len(said) - len(command.words)
            if n_extra > RETRY_MAX_EXTRA:
                break
            if n_extra < 0:
                continue
            extra = said[:n_extra]
            if not _same_words(said[n_extra:], command.words):
                continue
            joined = "".join(extra)
            if (
                len(joined) <= 2
                or difflib.SequenceMatcher(None, joined, name).ratio() >= RETRY_NAME_SIMILARITY
            ):
                keep = j
        return keep

    def _find_command(self) -> _Found | None:
        """The name followed by a command, among the stable words. The name must start a
        sentence or follow a pause (« J'ai croisé Jason hier »: a real person); not for an end
        or a cancel said last, before a pause (the user's « …demain matin Jason fin de
        dictée », without « point » nor a pause Whisper's word times show)."""
        pending = self._s.pending[: self._s.stable]
        for i in range(len(pending)):
            rest = join(pending[i:])
            if not starts_with_name(rest, self.name):
                continue
            after = tokens(rest)[len(tokens(self.name)) :]
            command = next((c for c in self._commands if _same_words(after[: len(c.words)], c.words)), None)
            starts = (
                not i
                or self._ends_sentence(i)
                or pending[i].start - pending[i - 1].end >= PAUSE_BEFORE_NAME_S
                or self._after_pause(i)
            )
            if command is None:
                if starts and (found := self._help_at(i, pending)) is not None:
                    return found
                continue
            stop = _word_index(pending[i:], len(tokens(self.name)) + len(command.words))
            if stop is None:
                continue
            said_last = command.kind in ("end", "cancel") and i + stop == len(self._s.pending)
            if starts or said_last:
                return _Found(i, i + stop, command)
        return None

    def _after_pause(self, i: int) -> bool:
        """The ``i``-th pending word follows a pause seen by an earlier pass. Its start time
        does not tell: Whisper often stretches the name back over the pause before it
        (« voir » 5.68–6.36 s, « Jarvis » 6.36–10.02 s, said at 9.4 s; 10 December 2026)."""
        return any(n == len(self._heard) + i for _, n in self._pauses)

    def _help_at(self, i: int, pending: list[Word]) -> _Found | None:
        """A question for the help starting with the name at ``i``, up to the end of its
        sentence: a sentence end written by Whisper, or the last word heard before a pause."""
        if self.help is None:
            return None
        stop = next(
            (j + 1 for j in range(i + 1, len(pending)) if pending[j].text.rstrip()[-1:] in "?.!…"),
            None,
        )
        if stop is None and self._at_pause and len(pending) == len(self._s.pending):
            stop = len(pending)
        if stop is None or stop <= i + 1:
            return None
        question = join(pending[i:stop])
        request = self.help(question)
        if request is None:
            return None
        return _Found(i, stop, _Command([], "help", question), request)

    def _edit(self, phrase: str) -> None:
        log.info("Dictation command: « %s »", phrase)
        self._apply(self.formatter.format(phrase), phrase)

    # --- typing ----------------------------------------------------------------------------

    def _type(self, silence: float) -> None:
        """Type the stable words up to the last sentence end that is confirmed."""
        s, o = self._s, self.options
        if not s.stable:
            return
        state = (s.version, silence >= o.hold_pause_s)
        if state == self._checked:
            return
        self._checked = state
        long = self._time - self._buf_start > o.long_s
        whole = self._formatted(s.stable)
        for n in range(s.stable, 0, -1):
            after = s.stable - n
            if (after == 0 or after < o.hold_words) and silence < o.hold_pause_s:
                continue
            text = self._formatted(n).rstrip(_SPACES)
            ends = bool(text) and (
                text[-1] in _SENTENCE_END or (text[-1] == "»" and text[:-1].rstrip(_SPACES)[-1:] in ".?!…")
            )
            if long and text.endswith((",", ";", ":")):
                ends = True
            if ends and (after == 0 or whole.startswith(text)) and not self._name_waits(n):
                self._type_words(n)
                return

    def _name_waits(self, n: int) -> bool:
        """The words up to ``n`` end with the name starting a sentence, a command may follow."""
        last = self._s.pending[n - 1]
        return starts_with_name(last.text, self.name) and (n == 1 or self._ends_sentence(n - 1))

    def _formatted(self, n: int) -> str:
        return self.formatter.copy().format(join(self._s.pending[:n])).text

    def _ends_sentence(self, n: int) -> bool:
        """The first ``n`` pending words end a sentence (« …et voilà point » + « Jason »)."""
        text = self._formatted(n).rstrip(_SPACES)
        return not text or text[-1] in _SENTENCE_END

    def _type_words(self, n: int) -> None:
        words = self._s.pending[:n]
        raw = join(words)
        self._typed_raw += [w.text for w in words]
        self._deal(n)
        self._apply(self.formatter.format(raw), raw)

    def _apply(self, edit, raw: str) -> None:
        if edit.empty and not edit.message:
            return
        try:
            if edit.backspaces:
                self.injector.delete_backward(edit.backspaces)
            if edit.text:
                self.injector.type_text(edit.text)
        except Exception:
            self.formatter.reset()  # what is before the cursor is now unknown
            log.exception("Streaming dictation: typing failed")
            return
        piece = Piece(edit.text.rstrip(" "), raw, edit.backspaces, edit.message, typed=edit.text)
        if self.trace is not None:
            self.trace.typed(self._time, piece)
        self.on_typed(piece)

    def _deal(self, n: int) -> None:
        """The first ``n`` pending words are dealt with: the buffer may move past them."""
        s = self._s
        self._heard += s.pending[:n]
        self._prev = self._prev[n:]
        self._s = _State(s.pending[n:], max(0, s.stable - n), s.version + 1)
        while self._pauses and self._pauses[0][1] <= len(self._heard):
            start, self._buf_heard = self._pauses.pop(0)
            drop = min(len(self._frames), round((start - self._buf_start) / FRAME_S))
            del self._frames[:drop]
            self._buf_start += drop * FRAME_S


class StreamFeeder:
    """The microphone's audio to a streaming dictation, on a thread of its own, until it ends:
    by itself (« Jason, c'est fini », idle), or by :meth:`stop` (the sentence in progress
    typed, on that thread)."""

    def __init__(
        self,
        dictation: StreamingDictation,
        *,
        vad: Callable[[np.ndarray], np.ndarray] | None = None,
        busy: Callable[[], bool] = lambda: False,
    ) -> None:
        """``vad``: speech probability of each frame (Silero by default); ``busy``: the
        assistant speaks (its voice is not dictated)."""
        self.dictation = dictation
        self._vad = vad
        self._busy = busy
        self._queue: queue.Queue = queue.Queue()
        self._to_16k = StreamResampler()
        self._leftover = np.zeros(0, dtype=np.float32)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="dictation", daemon=True)
        self._thread.start()

    def push(self, chunk: np.ndarray, rate: int = SAMPLE_RATE) -> None:
        """Audio from the microphone (called on the audio thread: returns at once)."""
        self._queue.put((chunk, rate))

    def stop(self, reason: DictationEnd = DictationEnd.STOPPED) -> None:
        """End the dictation (returns at once: the last sentence is typed on its thread)."""
        self._queue.put(reason)

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _run(self) -> None:
        try:
            if self._vad is None:
                from aivoicecontrol.wake.vad import StreamingVad

                self._vad = StreamingVad()
        except Exception:
            log.exception("Streaming dictation unavailable")
            self._end(DictationEnd.STOPPED)
            return
        while not self.dictation.done:
            item = self._queue.get()
            if isinstance(item, DictationEnd):
                self._end(item)
                return
            try:
                self.feed(self._to_16k(*item))
            except Exception:
                log.exception("Streaming dictation failed on a block")
                self._end(DictationEnd.STOPPED)
                return

    def feed(self, audio: np.ndarray) -> None:
        """16 kHz audio, in 32 ms frames (a remainder waits for the next block)."""
        audio = np.concatenate([self._leftover, np.asarray(audio, dtype=np.float32)])
        whole = len(audio) // FRAME * FRAME
        self._leftover = audio[whole:]
        if not whole:
            return
        frames = audio[:whole].reshape(-1, FRAME)
        probs = self._vad(frames)
        busy = self._busy()
        for frame, prob in zip(frames, probs, strict=True):
            if self.dictation.done:
                return
            if not busy:
                self.dictation.feed(frame, float(prob))

    def _end(self, reason: DictationEnd) -> None:
        try:
            self.dictation.finish(reason)
        except Exception:
            log.exception("Dictation not finished")
            if not self.dictation.done:  # its end is still reported: the microphone is given back
                self.dictation.done = True
                self.dictation.end_trace(reason)
                self.dictation.on_end(reason)


def _commands(rules: LanguageRules) -> list[_Command]:
    commands = [_Command(tokens(p), "end", p) for p in rules.dictation_end]
    commands += [_Command(tokens(p), "cancel", p) for p in rules.dictation_cancel]
    commands += [_Command(tokens(" ".join(p)), "edit", " ".join(p)) for p in rules.edit_commands]
    commands += [_Command(tokens(p), "edit", p) for p in rules.voice_commands]
    commands = [c for c in commands if c.words]
    return sorted(commands, key=lambda c: len(c.words), reverse=True)  # the longest first


def _same_words(heard: list[str], wanted: list[str]) -> bool:
    """The words of a command, a close spelling tolerated for the longer ones (« dicté » for
    « dictée »)."""
    return len(heard) == len(wanted) and all(
        h == w or (min(len(h), len(w)) >= 4 and difflib.SequenceMatcher(None, h, w).ratio() >= 0.8)
        for h, w in zip(heard, wanted, strict=True)
    )


def _word_index(words: list[Word], n_tokens: int) -> int | None:
    """Number of words holding the first ``n_tokens`` tokens; None if a word is cut."""
    count = 0
    for i, w in enumerate(words):
        count += len(tokens(w.text))
        if count == n_tokens:
            return i + 1
        if count > n_tokens:
            return None
    return None
