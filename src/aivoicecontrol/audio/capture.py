"""Microphone capture (PortAudio via sounddevice).

The input stream is opened only while a capture is in progress: outside a
capture, the microphone is closed.
"""

from __future__ import annotations

import logging
import threading

import numpy as np

from aivoicecontrol.audio.wav import SAMPLE_RATE

log = logging.getLogger(__name__)


class CaptureError(RuntimeError):
    """The microphone could not be opened."""


class Recorder:
    def __init__(
        self, device: str | int | None = None, *, sample_rate: int = SAMPLE_RATE, max_duration_s: float = 300
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.max_samples = int(max_duration_s * sample_rate)
        self._stream = None
        self._chunks: list[np.ndarray] = []
        self._count = 0
        self._lock = threading.Lock()

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        import sounddevice as sd

        with self._lock:
            if self._stream is not None:
                return
            self._chunks, self._count = [], 0
            try:
                stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    device=self.device,
                    callback=self._callback,
                )
                stream.start()
            except Exception as exc:  # PortAudioError, invalid device…
                raise CaptureError(f"Cannot open microphone {self.device or '(default)'}: {exc}") from exc
            self._stream = stream

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("Audio status: %s", status)
        if self._count >= self.max_samples:
            return  # safety limit reached: further audio is dropped
        chunk = indata[:, 0].copy()
        self._chunks.append(chunk)
        self._count += len(chunk)

    def stop(self) -> np.ndarray:
        """Close the microphone and return the captured audio."""
        with self._lock:
            stream, self._stream = self._stream, None
            if stream is not None:
                stream.stop()
                stream.close()
            chunks, self._chunks = self._chunks, []
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks)[: self.max_samples]

    def cancel(self) -> None:
        """Close the microphone and discard the captured audio."""
        self.stop()

    def warm_up(self) -> None:
        """Open and immediately close the microphone once.

        The first opening initializes PortAudio and takes ~0.3-0.4 s, during which
        speech would be lost; later openings take a few milliseconds.
        Also checks early that the configured microphone can be opened.
        """
        self.start()
        self.cancel()
