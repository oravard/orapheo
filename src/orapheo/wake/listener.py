"""Standby listening: the assistant woken by its name, then the request captured.

The microphone's audio (outside push-to-talk captures) is analysed as it comes:

- **standby**: Silero finds the utterances; the first seconds of each are transcribed on
  this computer and compared with the name. Nothing else is kept: an utterance not starting
  with the name is forgotten at once.
- **capture**: the utterance started with the name; the audio is kept, from the name on,
  until the request ends, then handed over as a voice command. A silence alone does not end
  it: at each pause, ``judge`` (wake/turn.py: intonation and text) tells how long a silence is
  needed, short if the sentence looks finished, long if it is left hanging. The name alone
  waits longer for the request.
- **catch-back**: speech resuming within a second of sending (« …ouvre le dossier Images.
  Non, Vidéos ») withdraws the request if it has had no effect yet (``retract``): the capture
  goes on, and the whole request is sent once finished. Too late: what follows is a new
  request, without the name.
- **follow-up**: for a few seconds after an answer (once it has been read aloud), speaking
  starts a capture without the name.
- **answer**: an action awaits the user's confirmation (expect_answer()): once the question
  has been read, the next utterance, without the name, is given as the answer; none within the
  time allowed: None.
- **dictation**: a request judged at a pause to be « Jason, dictée » (``dictation``, given what
  the judge heard) starts a streaming dictation (dictation/stream.py) instead of being sent:
  the audio goes to it until it ends (« Jason, c'est fini »). A key pressed meanwhile, or
  listening stopped, ends it, the sentence in progress typed.

A short utterance not recognized as the name is held for a moment: a name said alone, before a
pause, is ambiguous for Whisper (« Jason » heard « Tschüss », « See you soon »); if speech
follows soon, both are checked together, the request giving the context.

**In the user's voice** (``voice``, once the name has been recorded, wake/voice.py): the
sound itself is compared with the user's takes, every half second; a close match is an alert,
and about a second later Whisper (``confirm``) checks that the name starts a sentence. The
name is then found anywhere (« …c'est bon pour moi. Jason, ferme la fenêtre. »), even said
from across the room (Silero misses that speech), and conversations are not transcribed. The
capture starts at the name.

During a capture, speech is detected more easily than in standby (far from the microphone,
Silero's probability stays under 0.5 half of the time): lower thresholds, and a sound clearly
above the room's level counts as speech, so that a request said from afar is not cut short.

**Commands without the name** (``bare``, wake/bare.py): a short utterance said alone, silence
before and after, in standby or as a follow-up, is transcribed and compared with the language's
list (« plus bas »): ``on_bare`` is given the command found (its keys are pressed); as a
follow-up, the request's end waits for the utterance to be judged, and a command drops the
request (it does not go to the model); misspelled by Whisper, it may be recognized by its sound
(``bare_voice``, wake/bare_voice.py). Without ``on_bare`` (being measured), the commands heard
are only noted in the trace. The transcription starts in the background early in the silence, and
the command is done as soon as it is written (``_bare_early``). Two short words may sound like
the name to the comparison with the user's takes (« plus bas » / « Jason », seen on a laptop's
microphone): a command written drops the alert; other words are held until Whisper has judged
it, and compared by their sound only if the name was not heard.

Nothing is analysed while the assistant speaks: its own voice must not wake it. Durations are
counted in audio time (samples received), which keeps the logic testable without a clock. Hence
one exception: after a suspend, no time has passed for them; what was under way is abandoned
(``GAP_S``), else a follow-up window still open would send whatever is said in the room.
"""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

import numpy as np

from orapheo.audio.wav import SAMPLE_RATE, StreamResampler
from orapheo.wake.bare import EarlyTranscription, Heard, IsolatedUtterance, bare_command, transcribed
from orapheo.wake.names import starts_with_name, strip_name
from orapheo.wake.vad import FRAME, LevelGate

if TYPE_CHECKING:
    from orapheo.dictation.stream import StreamingDictation
    from orapheo.wake.bare_voice import CommandVoice
    from orapheo.wake.trace import WakeTrace
    from orapheo.wake.voice import VoiceMatcher

log = logging.getLogger(__name__)

FRAME_S = FRAME / SAMPLE_RATE

# No audio for this long (by the clock): the computer was suspended, or the microphone closed.
# Longer than the follow-up window, over by then for the user.
GAP_S = 10.0
_GAP = object()  # in the queue, where the audio stopped


class WakeEvent(Enum):
    WAKE = "wake"  # the name was heard (or speech during the follow-up): capturing the request
    REQUEST = "request"  # the request ended: its audio is given
    RESUMED = "resumed"  # speech right after sending: the request was withdrawn, capture goes on
    CANCEL = "cancel"  # capture abandoned (the name alone, nothing after it; too long)
    FOLLOW_UP = "follow_up"  # a request may follow without the name
    STANDBY = "standby"  # follow-up over: back to waiting for the name
    DICTATION = "dictation"  # a streaming dictation started (it reports its own end)


@dataclass
class WakeOptions:
    threshold: float = 0.5  # speech probability starting an utterance
    neg_threshold: float = 0.35  # below it, speech has stopped
    pad_s: float = 0.3  # audio kept before the speech start (the first syllable)
    gap_s: float = 0.7  # silence ending an utterance in standby (spike 4.1)
    window_s: float = 3.0  # seconds transcribed to look for the name
    end_silence_s: float = 1.5  # silence ending a request, without ``judge``
    pause_s: float = 0.2  # silence after which a pause is judged
    recover_s: float = 1.0  # speech within this time after sending: the request is taken back
    answer_end_s: float = 0.8  # silence ending an answer to a confirmation (« oui »)
    answer_max_s: float = 8.0  # a longer answer ends there
    wait_after_name_s: float = 6.0  # the name alone: time left to start the request
    follow_up_s: float = 6.0  # after an answer: a request without the name
    max_capture_s: float = 300.0  # a longer capture is dropped
    short_s: float = 1.5  # a rejected utterance this short (the name alone?) is held...
    rejoin_s: float = 2.0  # ... and checked again with the speech following within this time
    capture_threshold: float = 0.3  # during a capture: speech from afar (Silero 0.3-0.6)...
    capture_neg_threshold: float = 0.15  # ... and its pauses
    loud_db: float = 8.0  # during a capture, a sound this far above the room's level...
    loud_frames: int = 3  # ... for this many frames in a row (not a key's click) is speech
    loud_min_prob: float = 0.05  # ... if Silero hears some voice in it
    # In the user's voice:
    voice_prob: float = 0.1  # speech this probable keeps the comparison running...
    voice_active_s: float = 2.5  # ... for this long (silence cannot hold the name)
    confirm_after_s: float = 1.0  # Whisper confirms the name with this much audio after it...
    confirm_before_s: float = 1.5  # ... and this much before (is it a sentence's start? More
    # silence before a faint name made Whisper invent « C'est parti. »: replay of spike 4.4)
    name_pad_s: float = 0.2  # the capture starts this long before the name
    # The templates checked against the room's noise (wake/voice.py, VoiceMatcher.background):
    background_prob: float = 0.05  # frames Silero hears no voice in...
    background_s: float = 3.0  # ... this much of them (the last ones)...
    background_every_s: float = 15.0  # ... compared every so many seconds of them


@dataclass
class Said:
    """A short utterance said alone (wake/bare.py)."""

    audio: np.ndarray
    state: str | None  # the listening's, at its start
    speech_s: float
    level_db: float | None
    until: float  # when its last words ended (audio time)
    heard: Heard | None = None  # once transcribed


EventCallback = Callable[[WakeEvent, "np.ndarray | None"], None]


class WakeListener:
    def __init__(
        self,
        name: str,
        detect: Callable[[np.ndarray], str],
        on_event: EventCallback,
        *,
        vad: Callable[[np.ndarray], np.ndarray] | None = None,
        busy: Callable[[], bool] = lambda: False,
        options: WakeOptions | None = None,
        load: Callable[[], None] = lambda: None,
        judge: Callable[[np.ndarray], float | None] | None = None,
        retract: Callable[[], bool] = lambda: False,
        voice: VoiceMatcher | None = None,
        confirm: Callable[[np.ndarray, float], str | None] | None = None,
        dictation: Callable[[str], StreamingDictation | None] | None = None,
        trace: WakeTrace | None = None,
        bare: Callable[[np.ndarray, Callable[[], bool]], str] | None = None,
        bare_commands: tuple = (),
        on_bare: Callable[[object], None] | None = None,
        bare_voice: CommandVoice | None = None,
        early: EarlyTranscription | None = None,
    ) -> None:
        """``detect`` transcribes the start of an utterance; ``vad`` gives the speech probability
        of each frame (default: :class:`StreamingVad`); ``busy`` is true while the assistant
        speaks; ``load`` prepares ``detect``'s model, on the listening thread; ``judge`` gives
        the silence needed to end a request paused after the audio given (default:
        ``end_silence_s``; None: the name alone, the request is still to come); ``retract``
        withdraws the request just sent, if still possible. ``voice``: the name compared with
        the user's takes; ``confirm(audio, at)`` then tells whether the name ending at ``at``
        seconds in ``audio`` starts a sentence: the text after it ("" for the name alone), or
        None (not the name, or a real Jason in a sentence); its ``details`` attribute, if any,
        tells what Whisper heard (for ``trace``). ``dictation``: given what the judge heard at a
        pause of a request, the streaming dictation it starts, or None. ``trace``: the alerts,
        captures and listening time noted for the statistics (wake/trace.py). ``bare``: the
        transcription of a short utterance said alone (its second argument tells whether it is
        still wanted, the speaker having not gone on; its ``details`` attribute, if any, gives
        Whisper's scores; called in the background too: ``early``), compared with
        ``bare_commands`` (wake/bare.py); ``on_bare`` is given the command found (a
        ``BareCommand``), on the listening thread; without it, the commands are only observed;
        ``bare_voice``: the sounds of the commands recognized so far, compared with an
        utterance whose text is not a command."""
        self.name = name
        self.detect = detect
        self.on_event = on_event
        self.busy = busy
        self.options = options or WakeOptions()
        self._vad = vad
        self._load = load
        self._judge = judge
        self._retract = retract
        self._voice = voice
        self._confirm = confirm
        self._start_dictation = dictation
        self._trace = trace
        self._bare = bare if bare_commands else None
        self._bare_commands = tuple(bare_commands)
        self._on_bare = on_bare if self._bare is not None else None
        self._bare_voice = bare_voice if self._bare is not None else None
        self._isolated = IsolatedUtterance()
        self._early = early or EarlyTranscription()
        # The command done before the silence after it was over: noted when it is.
        self._bare_done: tuple[Said, object, dict] | None = None
        self.last_capture: str | None = None  # the trace's id of the capture just ended
        self._dictation: StreamingDictation | None = None
        self._queue: queue.Queue[tuple[np.ndarray, int] | object | None] = queue.Queue()
        self._last_push: float | None = None  # clock time of the last audio (audio thread)
        self._thread: threading.Thread | None = None
        self._to_16k = StreamResampler()
        self._leftover = np.zeros(0, dtype=np.float32)
        self._generation = 0  # bumped by reset(), from any thread
        self._seen_generation = 0
        self._follow_up_wanted = False
        self._commands: queue.SimpleQueue = queue.SimpleQueue()  # answers expected or cancelled
        # The room without speech, for the templates' check (kept through _clear()).
        self._background: collections.deque[np.ndarray] = collections.deque(
            maxlen=round(self.options.background_s / FRAME_S)
        )
        self._background_due = self.options.background_every_s
        self._clear()

    # --- control (any thread) ----------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="wake", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join(timeout=5)
            self._thread = None

    def push(self, chunk: np.ndarray, rate: int = SAMPLE_RATE) -> None:
        """Audio from the microphone (called on the audio thread: returns at once)."""
        now = time.time()  # (the monotonic clock stops during a suspend on Linux)
        if self._last_push is not None and now - self._last_push > GAP_S:
            self._queue.put(_GAP)
        self._last_push = now
        self._queue.put((chunk, rate))

    def reset(self) -> None:
        """Abandon what is under way (a key was pressed: push-to-talk comes first)."""
        self._follow_up_wanted = False
        self._generation += 1
        self._queue.put((np.zeros(0, dtype=np.float32), SAMPLE_RATE))  # a dictation ends at once

    def dismiss(self) -> None:
        """The request just sent was not for the assistant: speech going on is not its end."""
        self._dismissed = True

    def follow_up(self) -> None:
        """An answer was given: once it has been read aloud, a request may follow without the
        name for a few seconds."""
        if self.options.follow_up_s > 0:
            self._follow_up_wanted = True

    def expect_answer(self, on_answer: Callable[[np.ndarray | None], None], timeout_s: float) -> None:
        """A question is being read: once it has been, the next utterance (no name needed) is
        given to ``on_answer``, on the listening thread; nothing within ``timeout_s``: None."""
        self._commands.put((on_answer, timeout_s))

    def cancel_answer(self) -> None:
        """The question was answered otherwise (a click): stop waiting for its answer."""
        self._commands.put(None)

    @property
    def in_voice(self) -> bool:
        """The name is recognized in the user's voice (not by transcription)."""
        return self._voice is not None

    @property
    def named(self) -> bool:
        """The capture under way started with the name recognized in the user's voice."""
        return self._named

    def drop_voice(self) -> None:
        """The comparison is unavailable: the name is looked for by transcription."""
        self._voice = self._bare_voice = None  # (the same encoder)

    @property
    def capturing(self) -> bool:
        return self._capture is not None

    @property
    def dictating(self) -> bool:
        return self._dictation is not None

    # --- listening thread --------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._load()
            if self._vad is None:
                from orapheo.wake.vad import StreamingVad

                self._vad = StreamingVad()
        except Exception:
            log.exception("Standby listening unavailable")
            return
        log.info("Standby listening for « %s »", self.name)
        self._trace_start()
        while (item := self._queue.get()) is not None:
            try:
                self._sync()
                if item is _GAP:
                    self._interrupted()
                    continue
                chunk, rate = item
                self.feed(self._to_16k(chunk, rate))
            except Exception:
                log.exception("Standby listening failed on a block")
                self._end_dictation()
                self._clear("error")
        self._end_dictation()  # listening stopped: the sentence in progress is typed
        self._end_capture_trace("key")
        if self._trace is not None:
            self._trace.stop()

    def _trace_start(self) -> None:
        if self._trace is None:
            return
        voice = self._voice
        model = getattr(voice, "model", None)
        self._trace.start(
            name=self.name,
            voice=voice is not None,
            templates=len(model.templates) if model is not None else None,
            threshold=round(model.threshold, 3) if model is not None else None,
        )

    # --- analysis (listening thread, or the tests) -------------------------------------

    def feed(self, audio: np.ndarray) -> None:
        """Analyse 16 kHz audio, in 32 ms frames (a remainder waits for the next block)."""
        audio = np.concatenate([self._leftover, np.asarray(audio, dtype=np.float32)])
        whole = len(audio) // FRAME * FRAME
        self._leftover = audio[whole:]
        if not whole:
            return
        frames = audio[:whole].reshape(-1, FRAME)
        probs = self._vad(frames) if self._vad is not None else np.zeros(len(frames))
        for frame, prob in zip(frames, probs, strict=True):
            self._frame(frame, float(prob))

    def _interrupted(self) -> None:
        """The audio stopped for a while (``GAP_S``): follow-up window, capture and expected answer
        are over; a question gets « nothing said ». A streaming dictation goes on."""
        if self._dictation is not None:
            return
        waiting = [self._answer_to] if self._answer_to is not None else []
        while not self._commands.empty():  # a question that was being read
            command = self._commands.get()
            waiting = [command[0]] if command is not None else []
        under_way = self._capture is not None or self._follow_until is not None
        self._follow_up_wanted = False
        self._clear("suspend")
        if under_way or waiting:
            log.info("No audio for a while (suspend?): back to standby")
            self.on_event(WakeEvent.STANDBY, None)
        for on_answer in waiting:
            on_answer(None)

    def _clear(self, why: str = "key") -> None:
        """Everything under way abandoned (``why``: for the trace of a capture in progress)."""
        self._end_capture_trace(why)
        pad = max(1, round(self.options.pad_s / FRAME_S))
        self._pre: collections.deque[np.ndarray] = collections.deque(maxlen=pad)
        self._speaking = False
        self._utterance: list[np.ndarray] | None = None  # standby: utterance being heard
        self._checked = False  # ... already compared with the name (and rejected)
        self._held: list[np.ndarray] | None = None  # short rejected utterance, and the silence after
        self._held_since = 0.0
        self._extra_s = 0.0  # held audio at the start of the utterance: a longer window
        self._capture: list[np.ndarray] | None = None  # the request being captured
        self._needed: float | None = None  # silence ending it, once the pause is judged
        self._sent: list[np.ndarray] | None = None  # request just sent, and the silence after
        self._sent_at = 0.0
        self._silence = 0.0
        self._awaiting = False  # the name alone: waiting for the request
        self._follow_until: float | None = None
        self._answer_to: Callable[[np.ndarray | None], None] | None = None  # expecting an answer...
        self._answer_until = 0.0  # ... until then
        self._answering = False  # the capture is an answer
        self._named = False  # ... started with the name recognized in the user's voice
        self._kind = "name"  # how the capture under way started (WakeListener._start_capture)
        self._score: float | None = None  # ... after a name alert: its score
        self._dismissed = False  # dismiss() was called
        # The capture ended last: how it started (« name », « transcribed », « follow_up »,
        # « catch_back ») and ended (« request », « too_long », « alone », « bare »: a command
        # without the name, as a follow-up).
        self.last_start: str | None = None
        self.last_end: str | None = None
        self.last_score: float | None = None  # the name alert's score (None: no alert)
        self._time = 0.0
        self._loud = LevelGate(self.options.loud_db, self.options.loud_frames)  # the loud rule
        # In the user's voice: recent audio (the name and what precedes it), the pending alert.
        self._recent: collections.deque[np.ndarray] = collections.deque(maxlen=round(8 / FRAME_S))
        self._alert: tuple[float, float, float, str, int] | None = None  # (start, end, score, take)
        self._capture_trace: dict | None = None  # the capture's id, how it started, its alert
        self._last_voice = -1e9
        self._last_sound = -1e9  # last frame of speech, even faint (from afar)
        self._isolated.reset()
        # Short words said during a name alert, no command: compared once the alert is refused.
        self._bare_held: Said | None = None
        self._not_name_until = -1e9  # a command was done: what was said before is not the name
        if self._voice is not None:
            self._voice.reset()

    def _sync(self) -> None:
        if self._seen_generation != self._generation:  # reset() from another thread
            self._seen_generation = self._generation
            self._end_dictation("key")
            self._clear()

    def _end_dictation(self, reason: str = "stopped") -> None:
        dictation, self._dictation = self._dictation, None
        if dictation is not None and not dictation.done:
            from orapheo.dictation.stream import DictationEnd

            try:
                dictation.finish(DictationEnd(reason))
            except Exception:
                log.exception("Dictation not finished")

    def _frame(self, frame: np.ndarray, prob: float) -> None:
        o = self.options
        self._sync()
        self._time += FRAME_S
        if self._dismissed:
            self._dismissed, self._sent = False, None
        busy = self.busy()
        if self._trace is not None:
            self._trace.floor_db = self._loud.floor
            self._trace.tick(
                FRAME_S,
                busy=busy,
                capturing=self._capture is not None or self._dictation is not None,
                speech=prob >= o.threshold,
                comparing=self._voice is not None and self._time - self._last_voice <= o.voice_active_s,
            )
        if self._dictation is not None:
            if not busy:  # (its own voice is not dictated)
                self._dictation.feed(frame, prob)
            if not self._dictation.done:
                return
            self._dictation = None  # over: back to standby
            self._clear()
            return
        if self._capture is not None:  # speech from afar: lower thresholds, and the loud rule
            loud = not busy and self._loud(frame) and prob >= o.loud_min_prob
            low, high = o.capture_neg_threshold, o.capture_threshold
            self._speaking = prob >= (low if self._speaking else high) or loud
        else:
            if not busy:
                self._loud(frame)  # the room's level, kept up to date
            self._speaking = prob >= (o.neg_threshold if self._speaking else o.threshold)
        if busy:  # the assistant speaks: its voice is not listened to
            if self._capture is None:
                self._utterance, self._checked, self._held, self._sent = None, False, None, None
                self._pre.clear()
            if self._voice is not None:
                self._voice.reset()
                self._recent.clear()
                self._alert = None
            self._isolated.reset()
            self._bare_held = None
            return
        if self._bare is not None:
            self._bare_frame(frame)
        if self._voice is not None:
            self._compare(frame, prob)
        if self._sent is not None and self._capture is None and self._catch_back(frame):
            return
        while not self._commands.empty():  # (the question has been read: the time counts now)
            self._command(self._commands.get())
        if self._answer_to is not None and self._capture is None and self._expecting(frame):
            return
        if self._follow_up_wanted:  # the answer has been read: the follow-up starts
            self._follow_up_wanted = False
            if self._capture is None:
                self._follow_until = self._time + o.follow_up_s
                if self._trace is not None:
                    self._trace.follow_up()
                self.on_event(WakeEvent.FOLLOW_UP, None)
        if self._capture is not None:
            self._capturing(frame)
        else:
            self._standby(frame)

    # --- commands without the name -------------------------------------------------------

    def _bare_state(self) -> str | None:
        """Where the listening stands for a command without the name: « standby »,
        « follow_up » (an answer was just read, or the follow-up capture under way), else None."""
        if self._answer_to is not None or self._sent is not None:
            return None
        if self._capture is not None:
            return "follow_up" if self._kind == "follow_up" and not self._answering else None
        return "follow_up" if self._follow_until is not None else "standby"

    def _bare_frame(self, frame: np.ndarray) -> None:
        isolated, began = self._isolated, time.monotonic()
        audio = isolated.push(frame, self._speaking, self._bare_state())
        if self._bare_done is not None and (audio is not None or not isolated.done):
            self._bare_finish(audio)
            if audio is not None:
                return
        if audio is None:
            if self._on_bare is not None and not isolated.done:
                self._bare_early(began)
            return
        said = self._said(audio)
        try:
            said.heard = self._early.result(isolated.words)  # (else transcribed below)
        except Exception:
            log.exception("Command without the name not transcribed")
            return
        command = bare_command(said.heard.text, self._bare_commands) if said.heard else None
        if self._alert is not None and command is None:  # the name, maybe: Whisper judges it first
            self._bare_held = said
            return
        self._bare_examine(said, began)

    def _said(self, audio: np.ndarray, heard: Heard | None = None) -> Said:
        i = self._isolated
        return Said(audio, i.state, i.speech_s, i.level_db, self._time - i.silence_s, heard)

    def _bare_early(self, began: float) -> None:
        """The words transcribed in the background before the silence after them is over, and
        the command done as soon as it is written."""
        isolated, early, o = self._isolated, self._early, self._isolated.options
        words = isolated.words
        if early.key != words:
            if isolated.quiet_for(o.early_s) and not early.running:
                generation, audio = self._generation, isolated.so_far()

                def wanted() -> bool:
                    return isolated.words == words and self._generation == generation

                early.start(words, lambda: transcribed(self._bare, audio, wanted))
            return
        if early.running or not isolated.quiet_for(o.act_s):
            return
        try:
            heard = early.result(words)
        except Exception:
            return  # (reported at the end of the silence)
        command = bare_command(heard.text, self._bare_commands)
        if command is None:
            return
        audio = isolated.so_far()
        said = self._said(audio, heard)
        isolated.done = True
        self._bare_done = (said, command, self._bare_do(said, command, began))

    def _bare_do(self, said: Said, command, began: float) -> dict:
        """The command done; what the trace tells of it. The silence before it is the delay the
        user feels (``began``: when its last frame was taken)."""
        alerted = self._alert is not None
        self._alert, self._bare_held = None, None  # not the name...
        self._not_name_until = self._time  # ... even if the comparison finds it later
        log.info("Command without the name: « %s » -> %s", said.heard.text, command.keys)
        if self._capture is not None and self._kind == "follow_up":
            self._drop_follow_up()
        delay = self._time - said.until + time.monotonic() - began
        try:
            self._on_bare(command)
        except Exception:
            log.exception("Command without the name not done")
        return {"acted": True, "after_s": round(delay, 2), **({"alerted": True} if alerted else {})}

    def _bare_finish(self, audio: np.ndarray | None) -> None:
        """The silence after a command already done is over (``audio``: the whole utterance), or
        was cut short (None: speech again, a key…): noted, and its sound learned."""
        (said, command, fields), self._bare_done = self._bare_done, None
        if audio is None:
            fields["cut_short"] = True
        else:
            said.audio = audio
        self._trace_bare(said, command, fields)
        if audio is not None:
            self._bare_learn(said)

    def _bare_learn(self, said: Said) -> None:
        if self._bare_voice is None:
            return
        try:
            self._bare_voice.learn(said.audio, said.speech_s, said.heard.text, self._bare_commands)
        except Exception:
            log.exception("Sound of the command without the name not kept")

    def _bare_examine(self, said: Said, began: float) -> None:
        generation = self._generation
        if said.heard is None:
            self._early.wait()  # (older words: one transcription at a time)
            try:
                said.heard = transcribed(self._bare, said.audio, lambda: True)
            except Exception:
                log.exception("Command without the name not transcribed")
                return
        if generation != self._generation:  # a key was pressed meanwhile
            return
        text = said.heard.text
        command = written = bare_command(text, self._bare_commands)
        fields: dict = {}
        if command is None and self._bare_voice is not None:  # misspelled? Its sound tells
            try:
                command, distance = self._bare_voice.guess(said.audio, self._bare_commands)
                if distance is not None:
                    fields["distance"] = round(distance, 3)
            except Exception:
                log.exception("Command without the name not compared by its sound")
            if generation != self._generation:
                return
            if command is not None:
                fields["by_voice"] = True
        # Only shown with ``orapheo -v``, in the terminal (and in the trace with ``--wake-trace``).
        if command is None:
            log.info("Short utterance said alone, not a command: « %s »", text)
        elif self._on_bare is None:
            log.info("Command without the name heard (observed only): « %s » -> %s", text, command.keys)
        if self._on_bare is not None:
            fields |= {"acted": False} if command is None else self._bare_do(said, command, began)
        self._trace_bare(said, command, fields)
        if written is not None:
            self._bare_learn(said)

    def _trace_bare(self, said: Said, command, fields: dict) -> None:
        if self._trace is None:
            return
        details = said.heard.details
        self._trace.bare(
            self._trace.new_id(),
            command=command.keys if command is not None else None,
            state=said.state,
            speech_s=round(said.speech_s, 2),
            level_db=None if said.level_db is None else round(said.level_db, 1),
            floor_db=None if self._loud.floor is None else round(self._loud.floor, 1),
            words=details.get("words"),
            avg_logprob=details.get("avg_logprob"),
            no_speech_prob=details.get("no_speech_prob"),
            stt_s=details.get("stt_s"),
            heard=said.heard.text,
            clip=said.audio,
            **fields,
        )

    def _drop_follow_up(self) -> None:
        """The follow-up capture was a command without the name: dropped, back to standby (the
        user scrolls, the conversation is over)."""
        self.last_start, self.last_end = self._kind, "bare"
        self._end_capture_trace("bare")
        self._capture, self._utterance, self._silence, self._needed = None, None, 0.0, None
        self._awaiting, self._follow_until = False, None
        self._pre.clear()
        self.on_event(WakeEvent.STANDBY, None)

    # --- in the user's voice -------------------------------------------------------------

    def _compare(self, frame: np.ndarray, prob: float) -> None:
        """The frame given to the comparison with the user's takes; an alert is kept until
        Whisper has confirmed it (standby only)."""
        o = self.options
        self._recent.append(frame)
        if prob >= o.voice_prob:
            self._last_voice = self._time
        if prob >= o.capture_neg_threshold or self._loud.run >= o.loud_frames:
            self._last_sound = self._time
        if prob < o.background_prob and not self._loud.run:
            self._background.append(frame)
            self._background_due -= FRAME_S
            if self._background_due <= 0 and len(self._background) == self._background.maxlen:
                self._background_due = o.background_every_s
                self._check_background()
        alerts = self._voice.push(frame, active=self._time - self._last_voice <= o.voice_active_s)
        standby = (
            self._capture is None and self._answer_to is None and self._follow_until is None
            and self._sent is None
        )  # fmt: skip
        alerts = [a for a in alerts if self._time - a.end_ago > self._not_name_until]
        if alerts and standby and self._alert is None:
            best = min(alerts, key=lambda a: a.score)
            start, end = self._time - best.start_ago, self._time - best.end_ago
            self._alert = (start, end, best.score, best.position, best.template)
            log.debug("Name alert %.3f (%s)", best.score, best.position)

    def _check_background(self) -> None:
        """Templates close to the room's noise are set aside: they would alert every few
        seconds, each alert transcribed by Whisper for nothing (a far take where only the
        noise was recorded; seen in a noisy classroom)."""
        try:
            muted = self._voice.background(np.concatenate(self._background))
        except Exception:
            log.exception("Templates not checked against the room's noise")
            return
        for index, position, distance in muted:
            if self._trace is not None:
                self._trace.write("muted", index=index, position=position, distance=round(distance, 3))
            log.warning(
                "Recording %d of the name (%s) set aside: it sounds like the room's noise (%.2f). "
                "Record the name again (settings, « Écoute » tab).",
                index + 1,
                position,
                distance,
            )

    def _since(self, t: float) -> tuple[list[np.ndarray], float]:
        """The recent frames from time ``t`` on, and the time where they actually start."""
        n = min(len(self._recent), max(1, int(np.ceil((self._time - t) / FRAME_S - 1e-6))))
        return list(self._recent)[-n:], self._time - n * FRAME_S

    def _standby_voice(self, frame: np.ndarray) -> None:
        o = self.options
        self._pre.append(frame)
        if self._follow_until is not None:  # follow-up: no name needed
            if self._speaking:
                self._follow_until = None
                self._start_capture(list(self._pre), awaiting=False, kind="follow_up")
                self._pre.clear()
            elif self._time >= self._follow_until:
                self._follow_until = None
                self.on_event(WakeEvent.STANDBY, None)
            return
        self._silence = 0.0 if self._speaking else self._silence + FRAME_S
        if self._alert is None:
            return
        start, end, score, position, template = self._alert
        said_alone = self._silence >= o.gap_s and self._time >= end + 0.3
        if self._time < end + o.confirm_after_s and not said_alone:
            return
        self._alert = None
        held, self._bare_held = self._bare_held, None
        frames, t0 = self._since(start - o.confirm_before_s)
        generation = self._generation
        failed = False
        try:
            text = self._confirm(np.concatenate(frames), end - t0) if self._confirm else ""
        except Exception:
            log.exception("Name confirmation failed")
            text, failed = None, True
        if generation != self._generation:  # a key was pressed meanwhile
            return
        alert = self._trace_alert(start, end, score, position, template, text, failed)
        if text is None:
            log.info("Name alert not confirmed (%.2f)", score)
            if held is not None:  # « plus bas », taken for the name
                self._bare_examine(held, time.monotonic())
            return
        log.info("Name heard (%.2f): « %s »", score, text)
        frames, _ = self._since(start - o.name_pad_s)
        # The name alone: nothing said after it (Whisper, given a second after the name, may
        # hear only « Jason ? » while the request has started, said faintly from afar).
        alone = not text.strip() and self._last_sound <= end + 0.2
        self._start_capture(frames, awaiting=alone, named=True, kind="name", alert=alert, score=score)

    def _trace_alert(
        self,
        start: float,
        end: float,
        score: float,
        position: str,
        template: int,
        text: str | None,
        failed: bool,
    ) -> str | None:
        """The alert noted for the statistics, with the sound around it (``--wake-trace``): its
        id, or None without a trace."""
        if self._trace is None:
            return None
        details = getattr(self._confirm, "details", None) or {}
        name, _ = self._since(start)
        name = name[: max(1, round((end - start) / FRAME_S))]
        level = 10.0 * float(np.log10(np.mean(np.concatenate(name) ** 2) + 1e-12))
        clip_start = self._time - len(self._recent) * FRAME_S
        ident = self._trace.new_id()
        self._trace.alert(
            ident,
            score=round(score, 3),
            position=position,
            template=template,
            name_s=round(end - start, 2),
            level_db=round(level, 1),
            floor_db=None if self._loud.floor is None else round(self._loud.floor, 1),
            confirmed=text is not None,
            alone=text is not None and not text.strip(),
            failed=failed,
            name_prob=details.get("name_prob"),
            avg_logprob=details.get("avg_logprob"),
            no_speech_prob=details.get("no_speech_prob"),
            echo=details.get("echo"),  # like the prompt's command, checked again: kept, refused
            words=details.get("words"),
            ago_s=round(self._time - end, 2),  # the name ended this long before the line's time
            clip_name=[round(start - clip_start, 2), round(end - clip_start, 2)],
            heard=details.get("heard", ""),
            clip=np.concatenate(list(self._recent)) if self._trace.text and self._recent else None,
        )
        return ident

    # --- standby, transcribed ------------------------------------------------------------

    def _standby(self, frame: np.ndarray) -> None:
        o = self.options
        if self._voice is not None:
            self._standby_voice(frame)
            return
        if self._utterance is None:
            if not self._speaking:
                self._pre.append(frame)
                if self._held is not None:
                    self._held.append(frame)
                    if self._time - self._held_since > o.rejoin_s:
                        self._held = None
                if self._follow_until is not None and self._time >= self._follow_until:
                    self._follow_until = None
                    self.on_event(WakeEvent.STANDBY, None)
                return
            if self._held is not None and self._follow_until is None:
                # Speech soon after a short rejected utterance: checked together (the held
                # audio already ends with the moments before this speech).
                self._utterance = [*self._held, frame]
                self._extra_s = len(self._held) * FRAME_S
            else:
                self._utterance = [*self._pre, frame]
                self._extra_s = 0.0
            self._held = None
            self._pre.clear()
            self._silence, self._checked = 0.0, False
            if self._follow_until is not None:  # follow-up: no name needed
                self._follow_until = None
                self._start_capture(self._utterance, awaiting=False, kind="follow_up")
                self._utterance = None
            return
        self._silence = 0.0 if self._speaking else self._silence + FRAME_S
        if not self._checked:
            self._utterance.append(frame)
            heard = len(self._utterance) * FRAME_S - self._extra_s
            if heard >= o.window_s or self._silence >= o.gap_s:
                self._check()
                if self._capture is not None:
                    return
        if self._silence >= o.gap_s:  # utterance over (not for us): forgotten
            self._utterance, self._checked = None, False

    def _command(self, command) -> None:
        if command is None:  # answered otherwise
            self._answer_to = None
            if self._answering:
                self._end_capture_trace("answered_otherwise")
                self._capture, self._answering = None, False
            return
        self._answer_to, self._answer_until = command[0], self._time + command[1]

    def _expecting(self, frame: np.ndarray) -> bool:
        """Waiting for an answer: speech starts it. True if the frame was used."""
        if self._speaking:
            self._utterance, self._held, self._sent, self._follow_until = None, None, None, None
            self._capture, self._answering, self._silence = [*self._pre, frame], True, 0.0
            self._named, self._kind = False, "answer"
            self._pre.clear()
            self._begin_capture_trace("answer")
            self.on_event(WakeEvent.WAKE, None)
            return True
        if self._time >= self._answer_until:  # nothing said
            on_answer, self._answer_to = self._answer_to, None
            on_answer(None)
            return False
        self._pre.append(frame)
        return True

    def _catch_back(self, frame: np.ndarray) -> bool:
        """Just after sending: speech resuming takes the request back. True if handled."""
        self._sent.append(frame)
        if not self._speaking:
            if self._time - self._sent_at > self.options.recover_s:
                self._sent = None
            return False
        sent, self._sent = self._sent, None
        if self._retract():
            log.info("Speech resumed: request taken back, capture goes on")
            self._capture, self._awaiting, self._needed = sent, False, None
            self._silence = 0.0
            self._pre.clear()
            self._begin_capture_trace("resumed")
            self.on_event(WakeEvent.RESUMED, None)
        else:  # it has already acted: what follows is a new request, without the name
            self._start_capture([*self._pre, frame], awaiting=False, kind="catch_back")
            self._pre.clear()
        return True

    def _check(self) -> None:
        o = self.options
        audio = np.concatenate(self._utterance)[: int((o.window_s + self._extra_s) * SAMPLE_RATE)]
        generation = self._generation
        try:
            text = self.detect(audio)
        except Exception:
            log.exception("Name detection failed")
            text = ""
        if generation != self._generation:  # a key was pressed meanwhile
            return
        self._checked = True
        if starts_with_name(text, self.name):
            log.info("Name heard: « %s »", text)
            awaiting = not strip_name(text, self.name).strip() and self._silence >= o.gap_s
            self._start_capture(self._utterance, awaiting=awaiting, kind="transcribed")
            self._utterance = None
        else:
            # Only shown with ``orapheo -v``, in the terminal: nothing is kept.
            log.info("Utterance without the name: « %s »", text)
            speech_s = len(self._utterance) * FRAME_S - self._silence - self._extra_s
            if not self._extra_s and self._silence >= o.gap_s and speech_s <= o.short_s:
                self._held, self._held_since = list(self._utterance), self._time  # the name alone?
            self._utterance = []  # the rest of the utterance is not kept

    def _start_capture(
        self,
        frames: list[np.ndarray],
        *,
        awaiting: bool,
        named: bool = False,
        kind: str = "name",
        alert: str | None = None,
        score: float | None = None,
    ) -> None:
        """``kind``, ``alert``: how the capture started, and the alert it follows (trace);
        ``score``: that alert's."""
        self._capture = list(frames)
        self._named = named
        self._kind, self._score = kind, score
        self._answering = False
        self._awaiting = awaiting
        self._needed = None
        self._begin_capture_trace(kind, alert)
        self.on_event(WakeEvent.WAKE, None)

    def _begin_capture_trace(self, kind: str, alert: str | None = None) -> None:
        if self._trace is not None:
            self._end_capture_trace("key")  # (never left open: a key is the only way)
            self._capture_trace = {"id": self._trace.new_id(), "start": kind, "alert": alert}

    def _end_capture_trace(self, end: str, audio: np.ndarray | None = None) -> None:
        """The capture under way noted with how it ended (before it is dropped)."""
        current = getattr(self, "_capture_trace", None)
        if current is None or self._trace is None:
            return
        self._capture_trace = None
        self.last_capture = current["id"]
        capture = getattr(self, "_capture", None) or []
        if audio is None and capture and self._trace.text:
            audio = np.concatenate(capture)
        self._trace.capture(
            current["id"],
            start=current["start"],
            end=end,
            alert=current["alert"],
            duration_s=round(len(capture) * FRAME_S, 2),
            audio=audio,
        )

    def _capturing(self, frame: np.ndarray) -> None:
        o = self.options
        self._capture.append(frame)
        if self._speaking:
            self._silence, self._awaiting, self._needed = 0.0, False, None
        else:
            self._silence += FRAME_S
        if self._answering:
            if self._silence >= o.answer_end_s or len(self._capture) * FRAME_S > o.answer_max_s:
                audio = np.concatenate(self._capture)
                self._end_capture_trace("answer", audio)
                on_answer, self._answer_to = self._answer_to, None
                self._capture, self._answering, self._silence = None, False, 0.0
                if on_answer is not None:
                    on_answer(audio)
            return
        if len(self._capture) * FRAME_S > o.max_capture_s:
            self._end(WakeEvent.CANCEL, "too_long")
            return
        if self._awaiting:
            if self._silence >= o.wait_after_name_s:
                self._end(WakeEvent.CANCEL, "alone")
            return
        if self._needed is None and self._judge is not None and self._silence >= o.pause_s:
            needed = self._judge_pause()
            if self._capture is None:  # a key was pressed meanwhile
                return
            if self._dictation_asked():
                return
            if needed is None:  # the name alone (Whisper had added a request in standby)
                self._awaiting = True
                return
            self._needed = needed
        if self._silence >= (self._needed if self._needed is not None else o.end_silence_s):
            if self._kind == "follow_up" and self._on_bare is not None and self._isolated.pending:
                return  # « plus bas »? Judged first (_bare_examine): not a request for the model
            self._end(WakeEvent.REQUEST)

    def _dictation_asked(self) -> bool:
        """The request heard so far starts a streaming dictation: the capture becomes one."""
        if self._start_dictation is None or self._answering:
            return False
        heard = getattr(self._judge, "last_text", "") or ""
        try:
            dictation = self._start_dictation(heard) if heard else None
        except Exception:
            log.exception("Dictation not started")
            dictation = None
        if dictation is None:
            return False
        log.info("« %s »: streaming dictation", heard)
        self._end_capture_trace("dictation")
        self._capture, self._utterance, self._silence, self._needed = None, None, 0.0, None
        self._awaiting, self._follow_until, self._sent = False, None, None
        self._pre.clear()
        self._dictation = dictation
        self.on_event(WakeEvent.DICTATION, None)
        return True

    def _judge_pause(self) -> float | None:
        """Judged on the speech and the first ``pause_s`` of silence, as Smart Turn was trained
        (a pause found with the name comes after 0.7 s: with it, a finished « …ouvre le
        navigateur » was judged hanging, and Whisper wrote a comma at its end)."""
        generation = self._generation
        extra = max(0, round((self._silence - self.options.pause_s) / FRAME_S))
        # (Longer than the capture: a name recognized in the voice, too faint for Silero.)
        keep = len(self._capture) - extra
        frames = self._capture[:keep] if extra and keep > 0 else self._capture
        if hasattr(self._judge, "last_text"):
            self._judge.last_text = ""  # (not the previous request's, if this judgement fails)
        try:
            needed = self._judge(np.concatenate(frames))
        except Exception:
            log.exception("End of request not judged: fixed silence")
            needed = self.options.end_silence_s
        if generation != self._generation:  # a key was pressed meanwhile: all abandoned
            self._seen_generation = self._generation
            self._clear()
        return needed

    def _end(self, event: WakeEvent, why: str = "request") -> None:
        audio = np.concatenate(self._capture) if event is WakeEvent.REQUEST else None
        self.last_start, self.last_end, self.last_score = self._kind, why, self._score
        self._end_capture_trace(why, audio)
        if event is WakeEvent.REQUEST and self.options.recover_s > 0:
            self._sent, self._sent_at = self._capture, self._time
        self._capture, self._utterance, self._silence = None, None, 0.0
        self._pre.clear()
        self.on_event(event, audio)
