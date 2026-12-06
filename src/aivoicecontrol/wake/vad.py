"""Silero voice activity detection fed as the audio comes (standby listening).

faster-whisper's Silero model (``get_speech_timestamps``) works on a whole recording; here the
model's state (``h``, ``c`` and the last samples of the previous frame) is kept from one call
to the next, so that the microphone's audio is analysed block by block, 32 ms frames at a time.
"""

from __future__ import annotations

import numpy as np

FRAME = 512  # samples per frame at 16 kHz (32 ms)
_CONTEXT = 64  # samples of the previous frame given with each frame


class StreamingVad:
    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT, dtype=np.float32)

    def __call__(self, frames: np.ndarray) -> np.ndarray:
        """Speech probability of each frame of ``frames`` (a whole number of frames, 16 kHz)."""
        frames = np.asarray(frames, dtype=np.float32).reshape(-1, FRAME)
        if not len(frames):
            return np.zeros(0, dtype=np.float32)
        contexts = np.concatenate([self._context[None, :], frames[:-1, -_CONTEXT:]])
        batch = np.concatenate([contexts, frames], axis=1)
        out, self._h, self._c = self._session.run(None, {"input": batch, "h": self._h, "c": self._c})
        self._context = frames[-1, -_CONTEXT:].copy()
        return np.asarray(out, dtype=np.float32).reshape(-1)
