"""Voice activity detection (Silero VAD, as shipped with faster-whisper).

Applied before every engine: removes silences, which prevents the hallucinations
Whisper produces on silent audio ("Merci.", repeated prompt words…) and avoids
sending silence to cloud APIs.
"""

from __future__ import annotations

import numpy as np

from aivoicecontrol.audio import SAMPLE_RATE
from aivoicecontrol.wake.vad import FRAME, RESET_AFTER_S, StreamingVad


def trim_silence(
    audio: np.ndarray,
    *,
    threshold: float = 0.5,
    min_speech_ms: int = 100,  # short enough for an isolated « point » after a pause
    min_silence_ms: int = 500,
    speech_pad_ms: int = 300,
    reset_after_s: float = RESET_AFTER_S,
) -> np.ndarray:
    """Return only the speech parts of ``audio`` (empty array if no speech).

    Cut as faster-whisper's ``get_speech_timestamps`` does, but with Silero's state forgotten
    after ``reset_after_s`` without speech (0: never, as faster-whisper): it drifts through
    long pauses (wake/vad.py), and a « point » said alone after a reflection pause scored 0.1
    to 0.4 and was cut (spikes/bench_late.py: 10 takes right out of 15 before, 14 now)."""
    if audio.size == 0:
        return audio
    audio = np.asarray(audio, dtype=np.float32)
    padded = np.pad(audio, (0, FRAME - audio.size % FRAME))
    probs = StreamingVad(reset_after_s)(padded.reshape(-1, FRAME))
    spans = _speech_spans(
        probs,
        audio.size,
        threshold,
        min_speech_ms * SAMPLE_RATE // 1000,
        min_silence_ms * SAMPLE_RATE // 1000,
        speech_pad_ms * SAMPLE_RATE // 1000,
    )
    if not spans:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate([audio[start:end] for start, end in spans])


def _speech_spans(
    probs: np.ndarray, length: int, threshold: float, min_speech: int, min_silence: int, pad: int
) -> list[list[int]]:
    """Speech segments (start, end samples) from the frames' probabilities: faster-whisper's
    ``get_speech_timestamps`` (1.2.1), without its maximum speech length (unbounded there)."""
    neg_threshold = max(threshold - 0.15, 0.01)
    spans: list[list[int]] = []
    start: int | None = None
    temp_end = 0  # where the silence under way began
    for i, prob in enumerate(probs):
        pos = i * FRAME
        if prob >= threshold:
            temp_end = 0
            if start is None:
                start = pos
            continue
        if start is None or prob >= neg_threshold:
            continue
        temp_end = temp_end or pos
        if pos - temp_end < min_silence:
            continue
        if temp_end - start > min_speech:
            spans.append([start, temp_end])
        start, temp_end = None, 0
    if start is not None and length - start > min_speech:
        spans.append([start, length])
    for i, span in enumerate(spans):
        if i == 0:
            span[0] = max(0, span[0] - pad)
        if i == len(spans) - 1:
            span[1] = min(length, span[1] + pad)
            continue
        gap = spans[i + 1][0] - span[1]
        if gap < 2 * pad:
            span[1] += gap // 2
            spans[i + 1][0] = max(0, spans[i + 1][0] - gap // 2)
        else:
            span[1] = min(length, span[1] + pad)
            spans[i + 1][0] = max(0, spans[i + 1][0] - pad)
    return spans


def warm_up() -> None:
    """Load the VAD model now rather than on the first dictation."""
    trim_silence(np.zeros(SAMPLE_RATE, dtype=np.float32))
