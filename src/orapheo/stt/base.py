"""Speech-to-text engine interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

import numpy as np


class SttError(RuntimeError):
    """Transcription failed (engine unavailable, API error, quota exceeded…)."""


class SttEngine(ABC):
    """Turns a mono float32 16 kHz audio buffer into text.

    Engines do not apply voice activity detection: silence trimming is done
    once, upstream, by the dictation pipeline, whatever the engine.
    """

    name: str = "engine"

    @property
    def label(self) -> str:
        """Engine and model, for logs and statistics."""
        return self.name

    def load(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Prepare the engine (load a model, open a connection). Optional; called once at startup."""

    def close(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Free what the engine holds (the model's memory), for good."""

    @abstractmethod
    def transcribe(self, audio: np.ndarray, *, prompt: str | None = None) -> str:
        """Transcribe ``audio``. ``prompt`` biases style and vocabulary (Whisper initial prompt)."""
