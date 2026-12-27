"""Short, soft sounds marking the hands-free listening: name heard, request taken.

Generated here (two notes with fades), played without waiting on the speakers chosen for the
voice. A sound that cannot be played is only logged: it is a courtesy, not a function.
"""

from __future__ import annotations

import logging
import threading

import numpy as np

from orapheo.audio import devices

log = logging.getLogger(__name__)

RATE = 48_000
VOLUME = 0.12
NOTES = {  # two notes each: rising when listening starts, falling when the request is taken
    "wake": (660.0, 880.0),
    "end": (880.0, 660.0),
}
NOTE_S = 0.07
FADE_S = 0.012


def tone(kind: str) -> np.ndarray:
    t = np.arange(int(NOTE_S * RATE)) / RATE
    envelope = np.minimum(1.0, np.minimum(t, NOTE_S - t) / FADE_S)
    notes = [np.sin(2 * np.pi * f * t) * envelope for f in NOTES[kind]]
    return (VOLUME * np.concatenate(notes)).astype(np.float32)


def play(kind: str, device: str | int | None = None) -> None:
    """Play a sound in the background."""
    threading.Thread(target=_play, args=(kind, device), name="tone", daemon=True).start()


def _play(kind: str, device: str | int | None) -> None:
    try:
        import sounddevice as sd

        data = tone(kind)
        output = devices.find_output(device)
        devices.opened()  # the list of devices is not read again meanwhile
        try:
            with sd.OutputStream(samplerate=RATE, channels=1, dtype="float32", device=output) as stream:
                stream.write(np.concatenate([data, np.zeros(int(0.05 * RATE), dtype=np.float32)]))
        finally:
            devices.closed()
    except Exception as exc:
        log.debug("Sound %s not played: %s", kind, exc)
