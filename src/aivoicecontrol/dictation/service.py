"""Push-to-talk service: dictation, and voice commands for the agent, built from the configuration.

Two keys share the microphone, one capture at a time: the dictation key types the text, the
command key hands the request to the agent (:class:`AgentRunner`, on its own thread).

Shared by the command line (``aivc run``) and the tray application. Lifecycle::

    service = DictationService(config, on_status)
    service.load()    # slow: model loading (download on first use), microphone warm-up
    service.start()   # listen to the hotkey
    ...
    service.stop()

A new configuration means a new service; the loaded engine can be handed over when the
transcription settings did not change (:func:`engine_reusable`).
"""

from __future__ import annotations

import itertools
import logging
import threading
from typing import TYPE_CHECKING

from aivoicecontrol.config import Config
from aivoicecontrol.dictation.pipeline import DictationPipeline, Stage, Status, StatusCallback
from aivoicecontrol.dictation.postprocess import DictationFormatter, Punctuation
from aivoicecontrol.dictation.timings import TimingLog
from aivoicecontrol.stt.base import SttEngine

if TYPE_CHECKING:
    from aivoicecontrol.agent.agent import AgentResult, EventCallback
    from aivoicecontrol.agent.runner import AgentRunner, ConfirmRequest
    from aivoicecontrol.tts import Speaker

log = logging.getLogger(__name__)

# The command key (Right Shift) is also pressed to type capitals: the microphone only opens
# once it has been held this long alone, so typing never opens it. Speech starts later anyway.
COMMAND_START_DELAY_S = 0.2


def make_formatter(config: Config) -> DictationFormatter:
    d = config.dictation
    return DictationFormatter(
        config.language,
        d.punctuation,
        d.vocabulary,
        nonbreaking_spaces=d.nonbreaking_spaces,
        typographic_apostrophe=d.typographic_apostrophe,
    )


def engine_reusable(old: Config, new: Config) -> bool:
    """True when a loaded engine still matches the new configuration."""
    return old.stt == new.stt and old.language == new.language


class DictationService:
    def __init__(
        self,
        config: Config,
        on_status: StatusCallback,
        *,
        engine: SttEngine | None = None,
        confirm: ConfirmRequest | None = None,
        on_agent_event: EventCallback | None = None,
    ) -> None:
        """``confirm`` asks the user about agent actions needing a confirmation (refused without it);
        ``on_agent_event`` follows the agent's tool calls."""
        self.config = config
        self.on_status = on_status
        self.engine = engine
        self.formatter = make_formatter(config)
        self.pipeline: DictationPipeline | None = None
        self.agent: AgentRunner | None = None
        self.speaker: Speaker | None = None  # answers read aloud
        self._confirm = confirm
        self._fillers: dict[int, threading.Timer] = {}  # request -> « Voyons voir… » to come
        self._request_ids = itertools.count(1)
        self._last_filler = ""
        self._on_agent_event = on_agent_event
        self._hotkey = None
        self._command_hotkey = None
        self._injector = None
        self._timings: TimingLog | None = None
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._capture: bool | None = None  # current capture: True = command, False = dictation
        self._delayed_start: threading.Timer | None = None

    # --- lifecycle -----------------------------------------------------------------------

    def load(self) -> None:
        """Build and warm up every component. Raises on failure (missing permission, mic…)."""
        from aivoicecontrol.audio.capture import Recorder
        from aivoicecontrol.dictation import vad
        from aivoicecontrol.platform import create_hotkey, create_text_injector
        from aivoicecontrol.stt import create_engine

        config = self.config
        self._injector = create_text_injector(config)
        self._hotkey = create_hotkey(config)
        if config.hotkey.command_key:
            self._command_hotkey = create_hotkey(config, config.hotkey.command_key)
        if self.engine is None:
            engine = create_engine(config)
            engine.load()
            self.engine = engine
        vad.warm_up()
        recorder = Recorder(
            config.audio.input_device,
            max_duration_s=config.audio.max_capture_s,
            keep_open=config.audio.keep_open,
            preroll_s=config.audio.preroll_s,
        )
        recorder.warm_up()
        self._timings = TimingLog(self.engine.label)
        self.pipeline = DictationPipeline(
            self.engine,
            self._injector,
            recorder,
            formatter=self.formatter,
            on_status=self._on_status,
            on_command=self._on_request,
        )
        if self._command_hotkey is not None:
            from aivoicecontrol.agent.runner import AgentRunner

            confirm = self._confirming if self._confirm is not None else None
            self.agent = AgentRunner(config, confirm=confirm, on_event=self._on_agent_event)
            self.agent.start()  # the tool servers start in the background
            self.set_speech(config.tts.enabled)

    def start(self) -> None:
        if self.pipeline is None or self._hotkey is None:
            raise RuntimeError("load() must be called first")
        self.pipeline.start()
        self._hotkey.start(
            lambda: self._on_start(False), lambda: self._on_finish(False), lambda: self._on_cancel(False)
        )
        if self._command_hotkey is not None:
            self._command_hotkey.start(
                lambda: self._on_start(True), lambda: self._on_finish(True), lambda: self._on_cancel(True)
            )

    def stop(self) -> None:
        for hotkey in (self._hotkey, self._command_hotkey):
            if hotkey is not None:
                hotkey.stop()
        self._hotkey = self._command_hotkey = None
        with self._lock:
            if self._delayed_start is not None:
                self._delayed_start.cancel()
                self._delayed_start = None
        self._cancel_fillers()
        if self.pipeline is not None:
            self.pipeline.stop()
        if self.agent is not None:
            self.agent.stop()
            self.agent = None
        if self.speaker is not None:
            self.speaker.close()
            self.speaker = None
        close = getattr(self._injector, "close", None)
        if close is not None:
            close()
        self._injector = None

    # --- controls ------------------------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def set_paused(self, paused: bool) -> None:
        """While paused, the hotkey is ignored and the microphone is closed."""
        if paused:
            if self.speaker is not None:
                self.speaker.stop()
            self._paused.set()
        else:
            self._paused.clear()
        recorder = self.pipeline.recorder if self.pipeline is not None else None
        if recorder is None:
            return
        if paused:
            recorder.close()
        else:
            try:
                recorder.open()
            except Exception as exc:  # opened again at the next key press, which reports it
                log.warning("Microphone not reopened: %s", exc)

    def set_speech(self, enabled: bool) -> str:
        """Read the answers aloud or not. Returns why it is impossible ("" when done)."""
        if not enabled or self.agent is None:
            if self.speaker is not None:
                self.speaker.close()
                self.speaker = None
            return ""
        if self.speaker is None:
            from aivoicecontrol.tts import create_speaker
            from aivoicecontrol.tts.pocket import available

            if not available():
                return "Lecture à voix haute non installée (option « tts »)."
            self.speaker = create_speaker(self.config)
            self.speaker.start()  # the voice loads in the background
        return ""

    @property
    def punctuation(self) -> Punctuation:
        return self.formatter.punctuation

    def set_punctuation(self, mode: Punctuation) -> None:
        self.formatter.punctuation = mode

    def _on_status(self, status: Status) -> None:
        if self._timings is not None:
            self._timings.record(status)
        self.on_status(status)

    # --- hotkeys (one capture at a time; the other key is ignored meanwhile) --------------

    def _on_start(self, command: bool) -> None:
        self._cancel_fillers()  # the user speaks: no waiting sentence over them
        with self._lock:
            if self.paused or self.pipeline is None or self._capture is not None:
                return
            self._capture = command
            # The user speaks over the answer: stop reading it, and keep it out of the capture.
            if self.speaker is not None and self.speaker.stop():
                self.pipeline.recorder.drop_preroll()
            if command and COMMAND_START_DELAY_S > 0:
                self._delayed_start = threading.Timer(COMMAND_START_DELAY_S, self._start_delayed)
                self._delayed_start.daemon = True
                self._delayed_start.start()
                return
        self.pipeline.on_start(command)

    def _start_delayed(self) -> None:
        # Under the lock: a release at the same moment must see the microphone open.
        with self._lock:
            if self._delayed_start is None:  # released or cancelled meanwhile
                return
            self._delayed_start = None
            if self.pipeline is not None:
                self.pipeline.on_start(True)

    def _end_capture(self, command: bool) -> bool:
        """Release the capture owned by this key; False if it owned none, or never opened the mic."""
        with self._lock:
            if self._capture is not command:
                return False
            self._capture = None
            if self._delayed_start is not None:  # the microphone never opened
                self._delayed_start.cancel()
                self._delayed_start = None
                return False
        return self.pipeline is not None and self.pipeline.recorder.recording

    # A capture started before a pause still ends normally; without a capture, nothing happens.
    def _on_finish(self, command: bool) -> None:
        if self._end_capture(command):
            self.pipeline.on_finish()

    def _on_cancel(self, command: bool) -> None:
        if self._end_capture(command):
            self.pipeline.on_cancel()

    # --- voice commands --------------------------------------------------------------------

    def _on_request(self, status: Status) -> None:
        if self.agent is None:
            return
        voice = {  # for the journal: what Whisper heard, and the time it took
            "heard": status.raw.strip(),
            "audio_s": round(status.audio_s, 2),
            "speech_s": round(status.speech_s, 2),
            "stt_s": round(status.stt_s, 2),
        }
        request_id = next(self._request_ids)
        delay = self.config.tts.filler_delay_s
        if self.speaker is not None and delay > 0:
            timer = threading.Timer(delay, self._say_filler, args=(request_id,))
            timer.daemon = True
            with self._lock:
                self._fillers[request_id] = timer
            timer.start()
        self.agent.submit(status.text, lambda result: self._on_answer(result, request_id), voice=voice)

    def _say_filler(self, request_id: int) -> None:
        """The answer is late: a few words, so that the user knows it is coming."""
        from aivoicecontrol.tts import filler

        with self._lock:
            if self._fillers.pop(request_id, None) is None or self._capture is not None:
                return
            speaker = self.speaker
        if speaker is None or self.paused:
            return
        sentence = filler(self.config.language, self._last_filler)
        if speaker.say(sentence, filler=True):
            self._last_filler = sentence

    def _cancel_fillers(self) -> None:
        with self._lock:
            timers, self._fillers = list(self._fillers.values()), {}
        for timer in timers:
            timer.cancel()

    def _confirming(self, request: str, action, tool):
        """A question for the user: the waiting sentence would talk over it."""
        self._cancel_fillers()
        return self._confirm(request, action, tool)

    def _on_answer(self, result: AgentResult, request_id: int = 0) -> None:
        from aivoicecontrol.agent.journal import notification

        with self._lock:
            timer = self._fillers.pop(request_id, None)
        if timer is not None:
            timer.cancel()

        self._on_status(
            Status(
                Stage.ANSWER,
                text=result.answer,
                message=notification(result),
                error=result.error,
                raw=result.request,
                latency_s=result.duration_s,
                command=True,
            )
        )
        if self.speaker is not None:
            from aivoicecontrol.tts import spoken_answer

            self.speaker.say(spoken_answer(result.answer, result.error))
