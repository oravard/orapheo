"""An online voice with a local voice behind it: the answer is always read.

The online voice (Azure) reads the answers; when it fails before its first sound (no network,
quota of the month used up, key refused, no answer within a few seconds), the answer is read
by Pocket TTS instead, and the online voice is left alone for a while (``OnlineVoiceError.
pause_s``) so that the following answers don't wait for the same failure. The local voice is
loaded in the background: the online voice can speak at once.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator

import numpy as np

from aivoicecontrol.tts.azure import OnlineVoiceError
from aivoicecontrol.tts.speaker import SpeechEngine

log = logging.getLogger(__name__)

LONG_PAUSE_S = 3600  # settings errors: not tried again before (the settings change restarts it)


class FallbackEngine:
    def __init__(
        self,
        primary: SpeechEngine,
        fallback: SpeechEngine | None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.label = primary.label + (f" (secours : {fallback.label})" if fallback else "")
        self.sample_rate = primary.sample_rate
        self.problem = ""  # why the online voice is not used right now
        self._clock = clock
        self._paused_until = float("-inf")
        self._fallback_ready = threading.Event()
        self._fallback_error = ""

    def load(self) -> None:
        if self.fallback is not None:
            threading.Thread(target=self._load_fallback, name="tts-fallback", daemon=True).start()
        try:
            self.primary.load()
        except Exception as exc:
            pause = exc.pause_s if isinstance(exc, OnlineVoiceError) else 30.0
            if self.fallback is None and pause >= LONG_PAUSE_S:
                raise  # wrong settings and nothing else to read: said in the settings
            self._failed(exc, pause)

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        if self._clock() >= self._paused_until:
            spoke = False
            try:
                for chunk in self.primary.stream(text, stop):
                    spoke = True
                    yield chunk
                self.problem = ""
                return
            except Exception as exc:
                self._failed(exc, exc.pause_s if isinstance(exc, OnlineVoiceError) else 30.0)
                if spoke:  # cut in the middle: the rest is not read twice
                    return
        if stop.is_set():
            return
        yield from self._stream_fallback(text, stop)

    def close(self) -> None:
        for engine in (self.primary, self.fallback):
            if (close := getattr(engine, "close", None)) is not None:
                close()

    def _failed(self, exc: Exception, pause: float) -> None:
        self.problem = str(exc) or type(exc).__name__
        self._paused_until = self._clock() + pause
        if self.fallback is not None:
            log.warning("Online voice failed (%s): local voice for %.0f s", self.problem, pause)
        else:
            log.warning("Online voice failed (%s)", self.problem)

    def _load_fallback(self) -> None:
        try:
            self.fallback.load()
            log.info("Fallback voice ready: %s", self.fallback.label)
        except Exception as exc:
            log.warning("Fallback voice not loaded: %s", exc)
            self._fallback_error = str(exc) or type(exc).__name__
        finally:
            self._fallback_ready.set()

    def _stream_fallback(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        if self.fallback is None:
            raise RuntimeError(f"voix en ligne indisponible ({self.problem}), et pas de voix de secours")
        while not self._fallback_ready.wait(0.1):  # still loading (downloaded the first time)
            if stop.is_set():
                return
        if self._fallback_error:
            raise RuntimeError(f"voix de secours indisponible : {self._fallback_error}")
        for chunk in self.fallback.stream(text, stop):
            audio = np.asarray(chunk, dtype=np.float32).reshape(-1)
            yield _resample(audio, self.fallback.sample_rate, self.sample_rate)


def _resample(audio: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target or not len(audio):
        return audio
    count = max(1, round(len(audio) * target / rate))
    return np.interp(np.linspace(0, len(audio) - 1, count), np.arange(len(audio)), audio).astype(np.float32)
