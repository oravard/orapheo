"""Push-to-talk dictation service: every component built from the configuration.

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

import logging
import threading

from aivoicecontrol.config import Config
from aivoicecontrol.dictation.pipeline import DictationPipeline, Status, StatusCallback
from aivoicecontrol.dictation.postprocess import DictationFormatter, Punctuation
from aivoicecontrol.dictation.timings import TimingLog
from aivoicecontrol.stt.base import SttEngine

log = logging.getLogger(__name__)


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
    def __init__(self, config: Config, on_status: StatusCallback, *, engine: SttEngine | None = None) -> None:
        self.config = config
        self.on_status = on_status
        self.engine = engine
        self.formatter = make_formatter(config)
        self.pipeline: DictationPipeline | None = None
        self._hotkey = None
        self._injector = None
        self._timings: TimingLog | None = None
        self._paused = threading.Event()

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
        if self.engine is None:
            engine = create_engine(config)
            engine.load()
            self.engine = engine
        vad.warm_up()
        recorder = Recorder(config.audio.input_device, max_duration_s=config.audio.max_capture_s)
        recorder.warm_up()
        self._timings = TimingLog(self.engine.label)
        self.pipeline = DictationPipeline(
            self.engine, self._injector, recorder, formatter=self.formatter, on_status=self._on_status
        )

    def start(self) -> None:
        if self.pipeline is None or self._hotkey is None:
            raise RuntimeError("load() must be called first")
        self.pipeline.start()
        self._hotkey.start(self._on_start, self._on_finish, self._on_cancel)

    def stop(self) -> None:
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        if self.pipeline is not None:
            self.pipeline.stop()
        close = getattr(self._injector, "close", None)
        if close is not None:
            close()
        self._injector = None

    # --- controls ------------------------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def set_paused(self, paused: bool) -> None:
        """While paused, the hotkey is ignored (the microphone stays closed)."""
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    @property
    def punctuation(self) -> Punctuation:
        return self.formatter.punctuation

    def set_punctuation(self, mode: Punctuation) -> None:
        self.formatter.punctuation = mode

    def _on_status(self, status: Status) -> None:
        if self._timings is not None:
            self._timings.record(status)
        self.on_status(status)

    def _on_start(self) -> None:
        if not self.paused and self.pipeline is not None:
            self.pipeline.on_start()

    # A capture started before a pause still ends normally; without a capture, nothing happens.
    def _on_finish(self) -> None:
        if self.pipeline is not None and self.pipeline.recorder.recording:
            self.pipeline.on_finish()

    def _on_cancel(self) -> None:
        if self.pipeline is not None and self.pipeline.recorder.recording:
            self.pipeline.on_cancel()
