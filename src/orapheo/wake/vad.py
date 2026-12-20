"""Silero voice activity detection fed as the audio comes (standby listening, dictation).

faster-whisper's Silero model (``get_speech_timestamps``) works on a whole recording; here the
model's state (``h``, ``c`` and the last samples of the previous frame) is kept from one call
to the next, so that the microphone's audio is analysed block by block, 32 ms frames at a time.

That state drifts through long stretches without speech: after 20 s of the room's noise, a
voice Silero scores 0.9 when fresh scores 0.02, and after 4 to 8 s of a reflection pause already
0.5 to 0.6 (the standby went deaf a minute or two after its start). It is forgotten after
``reset_after_s`` without speech, which keeps Silero as sensitive as when fresh.
"""

from __future__ import annotations

import numpy as np

FRAME = 512  # samples per frame at 16 kHz (32 ms)
_CONTEXT = 64  # samples of the previous frame given with each frame
RESET_AFTER_S = 2.0  # without speech this long, the model's state is forgotten...
QUIET_PROB = 0.3  # ... speech: a frame at least this probable


class StreamingVad:
    def __init__(self, reset_after_s: float = RESET_AFTER_S) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self._reset_frames = round(reset_after_s * 16_000 / FRAME) if reset_after_s > 0 else 0
        self.reset()

    def reset(self) -> None:
        self._forget()
        self._context = np.zeros(_CONTEXT, dtype=np.float32)

    def _forget(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._quiet = 0  # frames without speech in a row

    def __call__(self, frames: np.ndarray) -> np.ndarray:
        """Speech probability of each frame of ``frames`` (a whole number of frames, 16 kHz)."""
        frames = np.asarray(frames, dtype=np.float32).reshape(-1, FRAME)
        if not self._reset_frames:
            return self._run(frames)
        out = []
        while len(frames):
            # Pieces no longer than the reset delay: at most one reset falls in each.
            probs = self._run(frames[: self._reset_frames])
            for k, prob in enumerate(probs):
                self._quiet = self._quiet + 1 if prob < QUIET_PROB else 0
                if self._quiet >= self._reset_frames:
                    probs = probs[: k + 1]
                    self._forget()  # the frames after it are analysed again, from a fresh state
                    self._context = frames[k, -_CONTEXT:].copy()
                    break
            out.append(probs)
            frames = frames[len(probs) :]
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

    def _run(self, frames: np.ndarray) -> np.ndarray:
        if not len(frames):
            return np.zeros(0, dtype=np.float32)
        contexts = np.concatenate([self._context[None, :], frames[:-1, -_CONTEXT:]])
        batch = np.concatenate([contexts, frames], axis=1)
        out, self._h, self._c = self._session.run(None, {"input": batch, "h": self._h, "c": self._c})
        self._context = frames[-1, -_CONTEXT:].copy()
        return np.asarray(out, dtype=np.float32).reshape(-1)


class LevelGate:
    """A sound clearly above the room's level, as the audio comes: for speech from across the
    room, that Silero misses (a request captured in standby, wake/listener.py).

    The room's level is the 10th percentile of the frames' levels over the last ``window_s``
    seconds; a frame ``db`` above it, for ``frames`` frames in a row, is loud. Nothing is loud
    during the first second (no level known yet)."""

    def __init__(self, db: float, frames: int, window_s: float = 10.0) -> None:
        import collections

        self.db = db
        self.frames = frames
        self._levels: collections.deque[float] = collections.deque(maxlen=round(window_s * 16000 / FRAME))
        self._floor: float | None = None
        self.run = 0  # loud frames in a row so far

    @property
    def floor(self) -> float | None:
        """The room's level (dBFS), once known."""
        return self._floor

    def __call__(self, frame: np.ndarray) -> bool:
        level = 10.0 * float(np.log10(np.mean(frame * frame) + 1e-12))
        self._levels.append(level)
        if self._floor is None or len(self._levels) % 16 == 0:
            self._floor = float(np.percentile(self._levels, 10))
        loud = len(self._levels) > 30 and level > self._floor + self.db
        self.run = self.run + 1 if loud else 0
        return self.run >= self.frames
