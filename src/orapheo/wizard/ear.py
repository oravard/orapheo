"""The guide listens: the microphone's level, what to say about it, and the end of a sentence.

The guide is silent while it listens, or it would hear itself: an ``Ear`` is opened once a line
is said, and closed before the next one. Nothing recorded leaves the memory.
"""

from __future__ import annotations

import collections
import threading
import time
from collections.abc import Callable

import numpy as np

from orapheo.audio import level
from orapheo.audio.level import VOICE_ABOVE_DB, LevelMeter, Reading
from orapheo.audio.wav import SAMPLE_RATE, StreamResampler

KEPT_S = 30.0
# A verdict on the voice: at the first pause of a few words, or after this long without one
WORDS_S, PAUSE_S, TALK_S = 1.5, 0.8, 6.0
NOTHING_S = 10.0  # nobody heard for this long
DEAD_S = 1.0  # no sound at all, beyond the meter's own delay: some microphones wake up slowly


class Ear:
    """A microphone open for a while (``Recorder``), its level measured and its sound kept."""

    def __init__(self, device: str | None, recorder_factory: Callable | None = None) -> None:
        self.device = device
        self.meter = LevelMeter()
        self._new_recorder = recorder_factory or self._usual
        self._recorder = None
        self._lock = threading.Lock()
        self._blocks: collections.deque[tuple[np.ndarray, int]] = collections.deque()
        self._seconds = 0.0
        self._new: list[tuple[np.ndarray, int]] = []

    @staticmethod
    def _usual(device: str | None):
        from orapheo.audio.capture import Recorder

        return Recorder(device, keep_open=True, watchdog=False)

    def start(self) -> None:
        """Raises ``CaptureError`` when the microphone cannot be opened."""
        self.meter.reset()
        recorder = self._new_recorder(self.device)
        recorder.set_listener(self._heard)
        recorder.open()
        self._recorder = recorder

    def stop(self) -> None:
        recorder, self._recorder = self._recorder, None
        if recorder is not None:
            recorder.set_listener(None)
            recorder.close()

    def _heard(self, chunk: np.ndarray, rate: int) -> None:  # audio thread
        self.meter.feed(chunk, rate)
        with self._lock:
            self._blocks.append((chunk, rate))
            self._new.append((chunk, rate))
            self._seconds += len(chunk) / rate
            while self._seconds > KEPT_S:
                old, old_rate = self._blocks.popleft()
                self._seconds -= len(old) / old_rate

    def take(self) -> list[tuple[np.ndarray, int]]:
        """The blocks received since the last call."""
        with self._lock:
            new, self._new = self._new, []
        return new

    def last(self, seconds: float) -> tuple[np.ndarray, int]:
        """(the last seconds heard, their rate)."""
        with self._lock:
            blocks = list(self._blocks)
        if not blocks:
            return np.zeros(0, dtype=np.float32), SAMPLE_RATE
        rate = blocks[-1][1]
        audio = np.concatenate([b for b, r in blocks if r == rate])
        return audio[-max(1, round(seconds * rate)) :], rate


class MicCheck:
    """From the meter's readings, one verdict to say aloud (``audio.level``'s, ``WAITING`` for
    « nobody was heard »): the meter's own changes several times a sentence."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.restart()

    def restart(self) -> None:
        self._started = self._clock()
        self._dead_since: float | None = None
        self._voice_since: float | None = None
        self._loud_at = 0.0
        self._voice = ""  # the last verdict on a voice
        self._clipped = False

    @property
    def spoken_s(self) -> float:
        """Since the first words; 0: none yet."""
        return self._clock() - self._voice_since if self._voice_since is not None else 0.0

    def read(self, reading: Reading) -> str | None:
        """The verdict once it is sure, else None."""
        now = self._clock()
        if reading.verdict in (level.NO_SIGNAL, level.MUTED):
            self._dead_since = self._dead_since or now
            return reading.verdict if now - self._dead_since >= DEAD_S else None
        self._dead_since = None
        if reading.verdict == level.CLIPPING:
            self._clipped = True
        if reading.voice_db is not None or reading.verdict == level.CLIPPING:
            if self._voice_since is None:
                self._voice_since = self._loud_at = now
            if reading.verdict in (level.LOW, level.NOISY, level.GOOD):
                self._voice = reading.verdict
        if self._voice_since is None:
            return level.WAITING if now - self._started >= NOTHING_S else None
        if reading.noise_db is None or reading.level_db >= reading.noise_db + VOICE_ABOVE_DB:
            self._loud_at = now
        spoken = now - self._voice_since
        if spoken >= TALK_S or (spoken >= WORDS_S and now - self._loud_at >= PAUSE_S):
            return level.CLIPPING if self._clipped else self._voice or level.LOW
        return None


class Sentence:
    """A sentence said to the guide: its sound at 16 kHz, and whether it is over (Silero)."""

    SPEECH = 0.5  # probability of a frame
    MIN_SPEECH_S = 0.25
    END_S = 1.3  # silence after it
    MAX_S = 20.0

    def __init__(self, vad: Callable[[np.ndarray], np.ndarray] | None = None) -> None:
        if vad is None:
            from orapheo.wake.vad import StreamingVad

            vad = StreamingVad()
        self._vad = vad
        self._resampler = StreamResampler()
        self._blocks: list[np.ndarray] = []
        self._rest = np.zeros(0, dtype=np.float32)
        self._speech = 0.0  # seconds
        self._quiet = 0.0  # ... since the last speech

    def feed(self, chunk: np.ndarray, rate: int) -> None:
        from orapheo.wake.vad import FRAME

        audio = self._resampler(chunk, rate)
        self._blocks.append(audio)
        self._rest = np.concatenate([self._rest, audio])
        whole = len(self._rest) // FRAME * FRAME
        if not whole:
            return
        frames, self._rest = self._rest[:whole], self._rest[whole:]
        for probability in self._vad(frames):
            if probability >= self.SPEECH:
                self._speech += FRAME / SAMPLE_RATE
                self._quiet = 0.0
            else:
                self._quiet += FRAME / SAMPLE_RATE

    @property
    def seconds(self) -> float:
        return sum(map(len, self._blocks)) / SAMPLE_RATE

    @property
    def spoken(self) -> bool:
        return self._speech >= self.MIN_SPEECH_S

    @property
    def over(self) -> bool:
        return self.spoken and (self._quiet >= self.END_S or self.seconds >= self.MAX_S)

    @property
    def audio(self) -> np.ndarray:
        return np.concatenate(self._blocks) if self._blocks else np.zeros(0, dtype=np.float32)
