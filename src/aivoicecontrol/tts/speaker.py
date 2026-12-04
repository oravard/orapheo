"""Reading answers aloud: synthesis on a worker thread, played as soon as the first words are ready.

One answer at a time: a new answer, or a key press (the user speaks again), interrupts the
current one at once. The audio played last is remembered: the microphone, kept open, has it
in its buffer of the last moments, and the capture that interrupts must not begin with it.
"""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator
from typing import Protocol

import numpy as np

log = logging.getLogger(__name__)

LEAD_S = 0.1  # silence before the speech: an audio output waking up may swallow the first sound
ECHO_WINDOW_S = 0.8  # audio played this recently may still be in the microphone's buffer


class SpeechEngine(Protocol):
    label: str
    sample_rate: int

    def load(self) -> None: ...

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]: ...


class Speaker:
    def __init__(
        self,
        engine: SpeechEngine,
        *,
        prepare: Callable[[str], str] = lambda text: text,
        output_device: str | int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``prepare`` turns an answer into speakable text (numbers in words…)."""
        self.engine = engine
        self.prepare = prepare
        self.output_device = output_device
        self.error = ""  # why the engine could not be loaded
        self.ready = threading.Event()  # loaded (or failed: see error)
        self._clock = clock
        self._jobs: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._buffer: collections.deque[np.ndarray] = collections.deque()
        self._lock = threading.Lock()
        self._last_sound = float("-inf")
        self._thread: threading.Thread | None = None

    # --- control (any thread) --------------------------------------------------------------

    def start(self) -> None:
        """Load the engine in the background (a few seconds, longer the first time: download)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
            self._thread.start()

    def say(self, text: str) -> None:
        """Read ``text`` aloud, interrupting what is being read."""
        if not text.strip():
            return
        self.stop()
        self._jobs.put(text)

    def stop(self) -> bool:
        """Interrupt the reading. True if audio was played just before: it may be in the
        microphone's buffer."""
        recent = self._clock() - self._last_sound < ECHO_WINDOW_S
        self._stop.set()
        try:
            while True:
                self._jobs.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            self._buffer.clear()
        return recent

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def speaking(self) -> bool:
        return self._clock() - self._last_sound < 0.2

    # --- worker ------------------------------------------------------------------------------

    def _run(self) -> None:
        try:
            self.engine.load()
            log.info("Speech ready: %s", self.engine.label)
        except Exception as exc:
            log.exception("Speech engine failed to load")
            self.error = str(exc) or type(exc).__name__
            self.ready.set()
            return
        self.ready.set()
        while (text := self._jobs.get()) is not None:
            self._stop.clear()
            try:
                self._speak(text)
            except Exception:
                log.exception("Reading aloud failed")

    def _speak(self, text: str) -> None:
        import sounddevice as sd

        spoken = self.prepare(text)
        if not spoken:
            return
        with self._lock:
            self._buffer.append(np.zeros(int(LEAD_S * self.engine.sample_rate), dtype=np.float32))
        stream = sd.OutputStream(
            samplerate=self.engine.sample_rate,
            channels=1,
            dtype="float32",
            device=self.output_device,
            callback=self._callback,
        )
        stream.start()
        try:
            for chunk in self.engine.stream(spoken, self._stop):
                if self._stop.is_set():
                    break
                with self._lock:
                    self._buffer.append(np.asarray(chunk, dtype=np.float32).reshape(-1))
            while not self._stop.is_set() and self._buffered():
                time.sleep(0.02)
        finally:
            if self._stop.is_set():
                stream.abort()
            else:
                stream.stop()  # lets the last samples play
            stream.close()

    def _buffered(self) -> bool:
        with self._lock:
            return bool(self._buffer)

    def _callback(self, outdata, frames, time_info, status) -> None:
        out = outdata[:, 0]
        filled = 0
        with self._lock:
            while filled < frames and self._buffer:
                chunk = self._buffer[0]
                n = min(frames - filled, len(chunk))
                out[filled : filled + n] = chunk[:n]
                filled += n
                if n == len(chunk):
                    self._buffer.popleft()
                else:
                    self._buffer[0] = chunk[n:]
        out[filled:] = 0
        if filled:
            self._last_sound = self._clock()
