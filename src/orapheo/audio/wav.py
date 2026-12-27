"""WAV <-> numpy conversion (16-bit PCM, mono)."""

from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000


def read_wav(path: str | Path) -> np.ndarray:
    """Read a 16 kHz mono 16-bit WAV file as a float32 array in [-1, 1]."""
    with wave.open(str(path)) as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(
                f"{path}: expected {SAMPLE_RATE} Hz mono 16-bit, got "
                f"{w.getframerate()} Hz, {w.getnchannels()} ch, {8 * w.getsampwidth()}-bit"
            )
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def to_wav_bytes(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Encode a float32 array in [-1, 1] as an in-memory 16-bit mono WAV file."""
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class StreamResampler:
    """Blocks of a stream at any rate to ``target`` (16 kHz); one resampler kept per rate, so that
    no click is heard at the blocks' boundaries."""

    def __init__(self, target: int = SAMPLE_RATE) -> None:
        self.target = target
        self._resamplers: dict[int, object] = {}

    def __call__(self, chunk: np.ndarray, rate: int) -> np.ndarray:
        if rate == self.target:
            return chunk
        import av

        resampler = self._resamplers.get(rate)
        if resampler is None:
            resampler = av.AudioResampler(format="flt", layout="mono", rate=self.target)
            self._resamplers[rate] = resampler
        frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(chunk, dtype=np.float32)[None, :], format="flt", layout="mono"
        )
        frame.sample_rate = rate
        out = [f.to_ndarray()[0] for f in resampler.resample(frame)]
        return np.concatenate(out).astype(np.float32) if out else np.zeros(0, dtype=np.float32)


def resample(audio: np.ndarray, from_rate: int, to_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Resample mono float32 audio (libswresample through PyAV, with anti-aliasing)."""
    if from_rate == to_rate or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    import av

    frame = av.AudioFrame.from_ndarray(
        np.ascontiguousarray(audio, dtype=np.float32)[None, :], format="flt", layout="mono"
    )
    frame.sample_rate = from_rate
    resampler = av.AudioResampler(format="flt", layout="mono", rate=to_rate)
    frames = [*resampler.resample(frame), *resampler.resample(None)]
    return np.concatenate([f.to_ndarray()[0] for f in frames]).astype(np.float32, copy=False)
