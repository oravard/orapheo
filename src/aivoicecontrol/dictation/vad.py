"""Voice activity detection (Silero VAD, as shipped with faster-whisper).

Applied before every engine: removes silences, which prevents the hallucinations
Whisper produces on silent audio ("Merci.", repeated prompt words…) and avoids
sending silence to cloud APIs.
"""

from __future__ import annotations

import numpy as np

from aivoicecontrol.audio import SAMPLE_RATE


def trim_silence(
    audio: np.ndarray,
    *,
    threshold: float = 0.5,
    min_speech_ms: int = 100,  # short enough for an isolated « point » after a pause
    min_silence_ms: int = 500,
    speech_pad_ms: int = 300,
) -> np.ndarray:
    """Return only the speech parts of ``audio`` (empty array if no speech)."""
    if audio.size == 0:
        return audio
    from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

    options = VadOptions(
        threshold=threshold,
        min_speech_duration_ms=min_speech_ms,
        min_silence_duration_ms=min_silence_ms,
        speech_pad_ms=speech_pad_ms,
    )
    timestamps = get_speech_timestamps(audio, options, sampling_rate=SAMPLE_RATE)
    if not timestamps:
        return np.zeros(0, dtype=np.float32)
    chunks, _ = collect_chunks(audio, timestamps, sampling_rate=SAMPLE_RATE)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def warm_up() -> None:
    """Load the VAD model now rather than on the first dictation."""
    trim_silence(np.zeros(SAMPLE_RATE, dtype=np.float32))
