"""Dictation pipeline: capture → VAD → transcription → post-processing → typing.

A capture can also be a voice command: capture → VAD → transcription → ``on_command`` (given
the REQUEST status: request, raw transcription, durations)
(the agent runs elsewhere, so dictation goes on while it works).

Hotkey callbacks (on_start / on_finish / on_cancel) return immediately; the heavy
work runs on a single worker thread, so dictations are processed in order.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

import numpy as np

from orapheo.audio import SAMPLE_RATE
from orapheo.audio.capture import CaptureError, Recorder
from orapheo.dictation.postprocess import Formatter, PlainFormatter
from orapheo.dictation.vad import trim_silence
from orapheo.platform.base import PlatformError, TextInjector
from orapheo.stt.base import SttEngine, SttError

if TYPE_CHECKING:
    from orapheo.agent.ticket import Ticket

log = logging.getLogger(__name__)

MIN_SPEECH_S = 0.2  # less speech than this after VAD is treated as nothing said


class Stage(Enum):
    LISTENING = "listening"
    CANCELLED = "cancelled"
    PROCESSING = "processing"
    NO_SPEECH = "no_speech"
    TYPED = "typed"
    COMMAND = "command"  # dictation voice command applied (text = its description)
    REQUEST = "request"  # voice command transcribed and handed to the agent (text = request)
    RETRACTED = "retracted"  # hands-free request taken back before any effect (text = request)
    ANSWER = "answer"  # agent done (text = its answer, message = what was really done)
    NOTICE = "notice"  # a scheduled task speaks (raw = title, message = notification, text = spoken)
    ERROR = "error"
    # Hands-free mode
    FOLLOW_UP = "follow_up"  # after an answer, a request may follow without the name
    STANDBY = "standby"  # waiting for the name again
    SLEEP = "sleep"  # the user asked to stop listening: microphone closed
    DICTATING = "dictating"  # streaming dictation under way (text = a piece just typed)


@dataclass
class Status:
    stage: Stage
    text: str = ""
    error: str = ""
    raw: str = ""  # transcription before post-processing
    message: str = ""  # voice command applied with this dictation
    deleted: int = 0  # characters erased before typing (editing commands)
    audio_s: float = 0.0  # captured duration
    speech_s: float = 0.0  # duration kept by the VAD
    latency_s: float = 0.0  # from key release to text typed
    # Breakdown of the latency (the rest is capture stop, queueing and post-processing)
    vad_s: float = 0.0
    stt_s: float = 0.0  # every transcription pass
    type_s: float = 0.0  # erasing and typing
    command: bool = False  # a voice command for the agent, not a dictation
    wake: bool = False  # captured in hands-free mode (after the name), not with a key
    lasting: bool = False  # a notice kept on screen until the user closes it
    ticket: Ticket | None = field(default=None, repr=False, compare=False)  # may be taken back


StatusCallback = Callable[[Status], None]


class DictationPipeline:
    def __init__(
        self,
        engine: SttEngine,
        injector: TextInjector,
        recorder: Recorder,
        *,
        formatter: Formatter | None = None,
        vad: Callable[[np.ndarray], np.ndarray] = trim_silence,
        on_status: StatusCallback = lambda status: None,
        on_command: Callable[[Status], None] | None = None,
        not_called: Callable[[str, Ticket], bool] | None = None,
    ) -> None:
        self.engine = engine
        self.injector = injector
        self.recorder = recorder
        self.formatter: Formatter = formatter or PlainFormatter()
        self.vad = vad
        self.on_status = on_status
        self.on_command = on_command
        # A hands-free request's text shows that nobody called: dropped, as nothing said.
        self.not_called = not_called
        self._command = False  # the current capture is a voice command
        self._queue: queue.Queue[tuple[np.ndarray, float, bool, str | None] | None] = queue.Queue()
        self._worker: threading.Thread | None = None

    # --- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(target=self._work, name="dictation", daemon=True)
            self._worker.start()

    def stop(self) -> None:
        self.recorder.close()
        if self._worker is not None:
            self._queue.put(None)
            self._worker.join(timeout=30)
            self._worker = None

    # --- hotkey callbacks (must return quickly) ------------------------------

    def on_start(self, command: bool = False) -> None:
        self._command = command
        try:
            self.recorder.start()
        except CaptureError as exc:
            self._emit(Status(Stage.ERROR, error=str(exc), command=command))
            return
        self._emit(Status(Stage.LISTENING, command=command))

    def on_finish(self) -> None:
        released_at = time.perf_counter()
        audio = self.recorder.stop()
        self._queue.put((audio, released_at, self._command, None))

    def submit_command(self, audio: np.ndarray, name: str, ticket: Ticket | None = None) -> None:
        """A request captured in hands-free mode, starting with the assistant's ``name``;
        ``ticket``: it may be taken back (nothing is then handed over)."""
        self._queue.put((audio, time.perf_counter(), True, name, ticket))

    def on_cancel(self) -> None:
        self.recorder.cancel()
        self._emit(Status(Stage.CANCELLED, command=self._command))

    # --- processing ----------------------------------------------------------

    def _work(self) -> None:
        while (job := self._queue.get()) is not None:
            self.process(*job)

    def process(
        self,
        audio: np.ndarray,
        released_at: float | None = None,
        command: bool = False,
        name: str | None = None,
        ticket: Ticket | None = None,
    ) -> Status:
        """Turn one capture into typed text (or a request). Synchronous; returns the final status."""
        if command:
            return self.process_command(audio, released_at, name, ticket)
        released_at = released_at or time.perf_counter()
        audio_s = audio.size / SAMPLE_RATE
        self._emit(Status(Stage.PROCESSING, audio_s=audio_s))
        try:
            t = time.perf_counter()
            speech = self.vad(audio)
            vad_s = time.perf_counter() - t
            speech_s = speech.size / SAMPLE_RATE
            if speech_s < MIN_SPEECH_S:
                return self._emit(Status(Stage.NO_SPEECH, audio_s=audio_s, speech_s=speech_s))
            t = time.perf_counter()
            raw = self.engine.transcribe(speech, prompt=self.formatter.prompt)
            if self.formatter.leading_mode_switch(raw):  # the new mode needs its own prompt
                raw = self.engine.transcribe(speech, prompt=self.formatter.prompt)
            stt_s = time.perf_counter() - t
            edit = self.formatter.format(raw)
            if edit.empty:
                if edit.message:
                    return self._emit(Status(Stage.COMMAND, text=edit.message, raw=raw, audio_s=audio_s))
                return self._emit(Status(Stage.NO_SPEECH, raw=raw, audio_s=audio_s, speech_s=speech_s))
            t = time.perf_counter()
            try:
                if edit.backspaces:
                    self.injector.delete_backward(edit.backspaces)
                self.injector.type_text(edit.text)
            except Exception:
                self.formatter.reset()  # what is before the cursor is now unknown
                raise
            type_s = time.perf_counter() - t
        except (SttError, PlatformError) as exc:
            return self._emit(Status(Stage.ERROR, error=str(exc), audio_s=audio_s))
        except Exception as exc:
            log.exception("Unexpected dictation failure")
            return self._emit(Status(Stage.ERROR, error=repr(exc), audio_s=audio_s))
        return self._emit(
            Status(
                Stage.TYPED,
                text=edit.text.rstrip(" "),
                message=edit.message,
                raw=raw,
                deleted=edit.backspaces,
                audio_s=audio_s,
                speech_s=speech_s,
                latency_s=time.perf_counter() - released_at,
                vad_s=vad_s,
                stt_s=stt_s,
                type_s=type_s,
            )
        )

    def process_command(
        self,
        audio: np.ndarray,
        released_at: float | None = None,
        name: str | None = None,
        ticket: Ticket | None = None,
    ) -> Status:
        """Transcribe a voice command (without dictation post-processing) and hand it over.
        ``name``: captured in hands-free mode, the request starts with the assistant's name
        (given to Whisper in the prompt, then removed). ``ticket``: taken back meanwhile, the
        request is dropped without a word (its capture goes on)."""
        from orapheo.wake.names import from_name, name_prompt, strip_name

        released_at = released_at or time.perf_counter()
        audio_s = audio.size / SAMPLE_RATE
        wake = name is not None
        if ticket is not None and ticket.stopped:
            return Status(Stage.CANCELLED, command=True, wake=wake)
        self._emit(Status(Stage.PROCESSING, audio_s=audio_s, command=True, wake=wake))
        try:
            t = time.perf_counter()
            speech = self.vad(audio)
            vad_s = time.perf_counter() - t
            speech_s = speech.size / SAMPLE_RATE
            if wake and speech_s < MIN_SPEECH_S:
                # The name was heard: speech is there, too faint for the VAD (far from the
                # microphone). Transcribed as captured; a name alone is removed below.
                speech, speech_s = audio, audio_s
            if speech_s < MIN_SPEECH_S:
                return self._emit(
                    Status(
                        Stage.NO_SPEECH,
                        audio_s=audio_s,
                        speech_s=speech_s,
                        command=True,
                        wake=wake,
                        ticket=ticket,
                    )
                )
            t = time.perf_counter()
            prompt = self.formatter.command_prompt
            raw = self.engine.transcribe(speech, prompt=name_prompt(name, prompt) if wake else prompt)
            stt_s = time.perf_counter() - t
        except SttError as exc:
            return self._emit(
                Status(Stage.ERROR, error=str(exc), audio_s=audio_s, command=True, wake=wake, ticket=ticket)
            )
        except Exception as exc:
            log.exception("Unexpected voice command failure")
            return self._emit(
                Status(Stage.ERROR, error=repr(exc), audio_s=audio_s, command=True, wake=wake, ticket=ticket)
            )
        dropped = ticket is not None and self.not_called is not None and self.not_called(raw, ticket)
        request = (
            ""
            if dropped
            else self.formatter.clean_request(strip_name(from_name(raw, name), name) if wake else raw)
        )
        if ticket is not None and ticket.stopped:
            return Status(Stage.CANCELLED, command=True, wake=wake)
        if not request:
            return self._emit(
                Status(
                    Stage.NO_SPEECH,
                    raw=raw,
                    audio_s=audio_s,
                    speech_s=speech_s,
                    command=True,
                    wake=wake,
                    ticket=ticket,
                )
            )
        status = self._emit(
            Status(
                Stage.REQUEST,
                text=request,
                raw=raw,
                audio_s=audio_s,
                speech_s=speech_s,
                latency_s=time.perf_counter() - released_at,
                vad_s=vad_s,
                stt_s=stt_s,
                command=True,
                wake=wake,
                ticket=ticket,
            )
        )
        if self.on_command is not None:
            try:
                self.on_command(status)
            except Exception:
                log.exception("Voice command hand-over failed")
        return status

    def _emit(self, status: Status) -> Status:
        try:
            self.on_status(status)
        except Exception:
            log.exception("Status callback failed")
        return status
