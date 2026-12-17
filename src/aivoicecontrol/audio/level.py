"""Microphone level, for the test of the settings window: how loud the voice is, how loud the
room is, whether the sound saturates, and what to do about it.

Levels are in dBFS (0 = the loudest sound the microphone can give), without the constant
offset some microphones add. The room's noise is the
quiet end of the last seconds; the voice, the blocks well above it (no voice detector needed:
the test asks the user to speak). What matters to the transcription is less the level itself
(Whisper copes with a quiet voice) than how far the voice stands above the noise.
"""

from __future__ import annotations

import collections
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from aivoicecontrol.translations import tr

FLOOR_DB = -90.0  # level of exact silence, kept finite
WINDOW_S = 5.0  # recent seconds the noise and the voice are measured on
PEAK_HOLD_S = 1.5
CLIP = 0.99  # a sample this close to full scale: saturation
CLIP_SHOWN_S = 2.0
NO_BLOCK_S = 2.0  # nothing received for this long: the microphone does not answer
ZEROS_S = 1.5  # only exact zeros for this long: muted, or not the right input
VOICE_ABOVE_DB = 10.0  # a block this far above the noise is the voice
MIN_VOICE_S = 0.3
LOW_VOICE_DB = -40.0
MIN_SNR_DB = 15.0
# Zone of the meter where a voice is best (level of the blocks, not of the peaks)
GOOD_ZONE = (-35.0, -10.0)

# Verdicts
OPENING, NO_SIGNAL, MUTED, CLIPPING, WAITING, LOW, NOISY, GOOD = (
    "opening", "no_signal", "muted", "clipping", "waiting", "low", "noisy", "good",
)  # fmt: skip


def db(value: float) -> float:
    return max(FLOOR_DB, 20 * np.log10(value)) if value > 0 else FLOOR_DB


@dataclass
class Reading:
    level_db: float  # the last block
    peak_db: float  # the highest sample of the last moments
    noise_db: float | None  # the room, None before a second of sound
    voice_db: float | None  # the voice, None until the user has spoken
    verdict: str
    message: str

    @property
    def snr_db(self) -> float | None:
        if self.voice_db is None or self.noise_db is None:
            return None
        return self.voice_db - self.noise_db


class LevelMeter:
    """Fed with the microphone's blocks (audio thread), read by the window (any thread)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Forget everything (another microphone chosen)."""
        with self._lock:
            self._started = self._clock()
            self._blocks: collections.deque[tuple[float, float, float]] = collections.deque()  # t, rms, s
            self._peaks: collections.deque[tuple[float, float]] = collections.deque()
            self._last_block = float("-inf")
            self._last_sound = float("-inf")
            self._last_clip = float("-inf")
            self._level = FLOOR_DB

    def feed(self, chunk: np.ndarray, sample_rate: int) -> None:
        if not len(chunk):
            return
        now = self._clock()
        samples = np.asarray(chunk, dtype=np.float32)
        peak = float(np.abs(samples).max())  # saturation: the raw samples
        # The level without the block's mean: some microphones add a constant offset (the
        # user's USB one: -46 dB, above its real noise at -52 dB), which is not sound.
        rms = db(float(np.std(samples)))
        with self._lock:
            self._last_block = now
            if peak > 0:
                self._last_sound = now
            if peak >= CLIP:
                self._last_clip = now
            self._level = rms
            self._blocks.append((now, rms, len(chunk) / sample_rate))
            self._peaks.append((now, db(peak)))
            while self._blocks and self._blocks[0][0] < now - WINDOW_S:
                self._blocks.popleft()
            while self._peaks and self._peaks[0][0] < now - PEAK_HOLD_S:
                self._peaks.popleft()

    def read(self) -> Reading:
        now = self._clock()
        with self._lock:
            blocks = [(rms, s) for t, rms, s in self._blocks if t >= now - WINDOW_S]
            peak = max((p for t, p in self._peaks if t >= now - PEAK_HOLD_S), default=FLOOR_DB)
            level = self._level if now - self._last_block < 0.5 else FLOOR_DB
            started, last_block, last_sound, last_clip = (
                self._started, self._last_block, self._last_sound, self._last_clip,
            )  # fmt: skip
        heard_s = sum(s for _, s in blocks)
        levels = np.array([rms for rms, _ in blocks]) if blocks else np.zeros(0)
        noise = float(np.percentile(levels, 10)) if heard_s >= 1.0 else None
        voice = None
        if noise is not None:
            loud = [(rms, s) for rms, s in blocks if rms >= noise + VOICE_ABOVE_DB]
            if sum(s for _, s in loud) >= MIN_VOICE_S:
                voice = float(np.percentile([rms for rms, _ in loud], 90))
        verdict, message = _verdict(now, started, last_block, last_sound, last_clip, noise, voice)
        return Reading(level, peak, noise, voice, verdict, message)


def _verdict(
    now: float,
    started: float,
    last_block: float,
    last_sound: float,
    last_clip: float,
    noise: float | None,
    voice: float | None,
) -> tuple[str, str]:
    since_start = now - started
    if now - max(last_block, started) >= NO_BLOCK_S:
        return NO_SIGNAL, tr(
            "Aucun son reçu : le micro ne répond pas (débranché, ou retenu par un autre programme ?)."
        )
    if last_block < started:
        return OPENING, tr("Ouverture du micro…")
    if now - max(last_sound, started) >= ZEROS_S:
        return MUTED, tr(
            "Silence absolu : le micro est coupé (sourdine) ou ce n'est pas la bonne entrée. "
            "Vérifiez-le dans les réglages du son du système."
        )
    if now - last_clip < CLIP_SHOWN_S:
        return CLIPPING, tr(
            "Saturation : le son est trop fort. Baissez le volume du micro dans les réglages du son "
            "du système, ou éloignez-vous un peu."
        )
    if noise is None:
        return OPENING, tr("Mesure du bruit de la pièce…") if since_start < NO_BLOCK_S else tr("Mesure…")
    if voice is None:
        return WAITING, tr(
            "Parlez normalement, à votre place habituelle. Bruit de la pièce : {noise} dB."
        ).format(noise=f"{noise:.0f}")
    snr = voice - noise
    if voice < LOW_VOICE_DB:
        return LOW, tr(
            "Voix faible ({voice} dB) : montez le volume du micro dans les réglages du son du "
            "système, ou rapprochez-vous."
        ).format(voice=f"{voice:.0f}")
    if snr < MIN_SNR_DB:
        return NOISY, tr(
            "Voix seulement {snr} dB au-dessus du bruit de la pièce : rapprochez-vous du micro, "
            "ou réduisez le bruit (ventilateur, fenêtre…)."
        ).format(snr=f"{snr:.0f}")
    return GOOD, tr("✓ Bon niveau : voix à {voice} dB, {snr} dB au-dessus du bruit de la pièce.").format(
        voice=f"{voice:.0f}", snr=f"{snr:.0f}"
    )
