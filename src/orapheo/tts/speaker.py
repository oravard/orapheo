"""Reading answers aloud: synthesis on a worker thread, played as soon as the first words are ready.

One answer at a time: a new answer, or a key press (the user speaks again), interrupts the
current one at once. A filler (« Voyons voir… », said while the agent works) is the exception:
it is never interrupted by the answer, which follows it, and is only said when nothing else is.
The audio played last is remembered: the microphone, kept open, has it in its buffer of the
last moments, and the capture that interrupts must not begin with it.

An output that no longer takes the audio is opened again: after a suspend during a reading
(« mets l'ordinateur en veille », answered aloud), the stream opened through PipeWire's JACK
stays open but is no longer pulled; the reading then never ended, and hands-free listening,
which ignores the microphone while the assistant speaks, stayed deaf until a key press.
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

from orapheo.audio import devices
from orapheo.audio.wav import StreamResampler

log = logging.getLogger(__name__)

# The audio output sleeps when unused (PipeWire suspends it after 5 s, then the sound chip
# saves power) and wakes up slowly: several words of an answer were lost. It is woken up
# beforehand (wake_output(): the user starts a request) and kept open while an answer may come;
# it closes once quiet again. Some speakers also fall asleep by themselves without signal, and
# silence does not wake them: meanwhile, a faint low tone is played (``wake_signal``).
LEAD_S = 0.1  # silence before the speech, output already awake
WAKE_LEAD_S = 0.5  # ... output opened just now (not woken up beforehand)
AWAKE_S = 1.0  # opened this long ago: awake
WAKE_HOLD_S = 60.0  # woken up for a request: kept open this long for its answer...
QUIET_HOLD_S = 20.0  # ... and this long after the last sound (follow-up, next answer)
SIGNAL_MAX_S = 15.0  # the wake-up tone stops after this, even without an answer
SIGNAL_FADE_S = 0.05  # fade-in of the tone: no click
# Audio played this recently (plus the output's latency) may still reach the microphone: the
# room's echo, the microphone's own latency (35 ms measured). It was 0.8 s, and with the silence
# the online voice adds at the end (0.95 s measured), a « oui » said as soon as the question was
# over was never heard (the user had to wait 2 to 3 s).
ECHO_WINDOW_S = 0.4
SILENT_LEVEL = 1e-3  # below this, the end of a reading is silence: not played (see above)
TAIL_KEPT_S = 0.05  # ... except this much (the very end of the last sound)
STALL_S = 1.5  # an open output not pulling audio for this long is opened again (once per answer)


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
        wake_signal: tuple[float, float] | None = None,
    ) -> None:
        """``prepare`` turns an answer into speakable text (numbers in words…); ``wake_signal``:
        (frequency in Hz, level in dBFS) of the tone waking the speakers up, None: silence."""
        self.engine = engine
        self.prepare = prepare
        self.output_device = output_device
        self.error = ""  # why the engine could not be loaded
        self.failure = ""  # why the last text was not read (an output that refuses it…)
        self.ready = threading.Event()  # loaded (or failed: see error)
        self._clock = clock
        self._jobs: queue.Queue[tuple[str, bool] | None] = queue.Queue()  # (text, filler)
        self._jobs_lock = threading.Lock()
        self._pending = 0  # jobs queued or being said
        self._busy = False  # a job is being said
        self._filler = False  # ... and it is a filler
        self._stop = threading.Event()
        self._buffer: collections.deque[np.ndarray] = collections.deque()
        self._lock = threading.Lock()
        self._last_sound = float("-inf")
        self._thread: threading.Thread | None = None
        self._output = None  # the open audio output (sounddevice OutputStream)
        self._output_lock = threading.Lock()
        self._opened_at = float("-inf")
        self._asked_rate = 0  # the engine's when it was opened
        self._rate = 0  # of the open output: the engine's, or its own when it refuses that one
        self._latency = 0.0  # of the open output (s): what it was given is heard this much later
        self._last_pull = float("-inf")  # the output last asked for audio
        self._hold_until = float("-inf")  # the output stays open until then (and while in use)
        self.wake_signal = wake_signal
        self._signal_until = float("-inf")  # the wake-up tone plays until then...
        self._signal_samples = 0  # ... samples of it played so far (phase, fade-in)

    # --- control (any thread) --------------------------------------------------------------

    def start(self) -> None:
        """Load the engine in the background (a few seconds, longer the first time: download)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="speaker", daemon=True)
            self._thread.start()

    def say(self, text: str, *, filler: bool = False) -> bool:
        """Read ``text`` aloud, interrupting what is being read, except a filler: the text
        follows it. A ``filler`` is only said when nothing is read or waiting. True if queued."""
        if not text.strip():
            return False
        with self._jobs_lock:
            if filler and (self._pending or not self.ready.is_set() or self.error):
                return False
            if not filler and self._busy and self._filler:
                self._drop_jobs()  # the filler goes on: a few words, then the answer
            elif not filler:
                self._interrupt()
            self._pending += 1
            self._jobs.put((text, filler))
        return True

    def wake_output(self) -> None:
        """An answer may come soon (a request is being said): wake the audio output up now,
        so that it is ready to play its first words. Any thread; returns at once (opening the
        output takes about 0.25 s), never raises."""
        now = self._clock()
        with self._output_lock:
            self._hold_until = max(self._hold_until, now + WAKE_HOLD_S)
        self._start_signal(now + SIGNAL_MAX_S)
        threading.Thread(target=self._wake_up, name="audio-wake", daemon=True).start()

    def _wake_up(self) -> None:
        try:
            self._open_output()
        except Exception as exc:
            log.warning("Audio output not woken up: %s", exc)

    def stop(self) -> bool:
        """Interrupt the reading. True if audio was played just before: it may be in the
        microphone's buffer."""
        recent = self._clock() - self._last_sound < self._echo_s
        with self._jobs_lock:
            self._interrupt()
        with self._lock:  # no answer awaited any more: no wake-up tone
            self._signal_until = float("-inf")
        return recent

    def _interrupt(self) -> None:
        self._stop.set()
        self._drop_jobs()
        with self._lock:
            self._buffer.clear()

    def _drop_jobs(self) -> None:
        try:
            while True:
                if self._jobs.get_nowait() is not None:
                    self._pending -= 1
        except queue.Empty:
            pass

    def close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(timeout=5)
            self._thread = None
        self._close_output()

    @property
    def speaking(self) -> bool:
        return self._clock() - self._last_sound < 0.2

    @property
    def busy(self) -> bool:
        """Something is to be read, is read, or was played too recently: the microphone may
        still hear it (hands-free listening ignores the audio meanwhile)."""
        if self.error:  # the voice never loaded: what is queued will never be read
            return False
        return self._pending > 0 or self._clock() - self._last_sound < self._echo_s

    @property
    def _echo_s(self) -> float:
        return ECHO_WINDOW_S + self._latency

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
        while True:
            try:
                job = self._jobs.get(timeout=0.5)
            except queue.Empty:
                self._close_if_quiet()
                continue
            if job is None:
                if (close := getattr(self.engine, "close", None)) is not None:
                    close()  # an online voice's connection
                break
            text, filler = job
            with self._jobs_lock:
                self._stop.clear()
                self._busy, self._filler = True, filler
            try:
                self._speak(text)
                self.failure = ""
            except Exception as exc:
                log.exception("Reading aloud failed")
                self.failure = str(exc) or type(exc).__name__
            finally:
                with self._jobs_lock:
                    self._busy = self._filler = False
                    self._pending -= 1

    def _speak(self, text: str) -> None:
        spoken = self.prepare(text)
        if not spoken:
            return
        opened_at = self._open_output()
        now = self._clock()
        if now - opened_at < AWAKE_S:  # not woken up beforehand: the tone, then the speech
            self._start_signal(now + SIGNAL_MAX_S)
            time.sleep(WAKE_LEAD_S)
        with self._lock:
            if self._clock() >= self._signal_until:  # no tone: a short silence first
                self._buffer.append(np.zeros(int(LEAD_S * self._rate), dtype=np.float32))
        quiet: list[np.ndarray] = []  # silence so far at the end: played only if sound follows
        resample = StreamResampler(self._rate)
        for chunk in self.engine.stream(spoken, self._stop):
            if self._stop.is_set():
                break
            chunk = resample(np.asarray(chunk, dtype=np.float32).reshape(-1), self.engine.sample_rate)
            loud = np.flatnonzero(np.abs(chunk) >= SILENT_LEVEL)
            if not len(loud):
                quiet.append(chunk)
                continue
            end = int(loud[-1]) + 1
            with self._lock:
                self._buffer.extend([*quiet, chunk[:end]])
                self._signal_until = float("-inf")  # the speech follows the tone
            quiet = [chunk[end:]] if end < len(chunk) else []
        kept = int(TAIL_KEPT_S * self._rate)
        if quiet and kept and not self._stop.is_set():
            with self._lock:
                self._buffer.append(np.concatenate(quiet)[:kept])
        revived = False
        while not self._stop.is_set() and self._buffered():
            time.sleep(0.02)
            if self._clock() - self._last_pull < STALL_S:
                continue
            if revived:  # opening it again did not help: the rest is not read
                log.warning("Audio output still not playing: reading abandoned")
                self._stop.set()
                break
            log.warning("Audio output not playing for %.0f s (after a suspend?): opening it again", STALL_S)
            revived = True
            with self._output_lock:
                self._close_locked(wait=False)
            try:
                self._open_output()
            except Exception as exc:
                log.warning("Audio output not opened again: %s", exc)
                self._stop.set()
                break
        if self._stop.is_set():  # interrupted: nothing more to play
            with self._lock:
                self._buffer.clear()

    # --- audio output --------------------------------------------------------------------

    def _open_output(self) -> float:
        """Open the audio output if needed (it then plays silence until there is speech).
        Returns when it was opened."""
        with self._output_lock:
            rate = self.engine.sample_rate
            if self._output is not None and self._asked_rate != rate:
                self._close_locked()
            if self._output is None:
                stream, self._rate = self._new_stream(rate)
                self._asked_rate = rate
                devices.opened()  # the list of devices is not read again while it is open
                try:
                    stream.start()
                except Exception:
                    self._close_stream(stream)
                    raise
                self._output, self._opened_at = stream, self._clock()
                self._latency = float(getattr(stream, "latency", 0.0) or 0.0)
                self._last_pull = self._opened_at  # (its first request comes a little later)
                log.debug("Audio output opened")
            return self._opened_at

    def _new_stream(self, rate: int):
        """(stream, its rate). An output chosen by its name takes one rate only (PipeWire's JACK:
        48 kHz; WASAPI: the device's own), and the voices have another: it is then opened at its
        own, and the voice brought to it."""
        import sounddevice as sd

        device = devices.find_output(self.output_device)

        def opened(rate: int):
            return sd.OutputStream(
                samplerate=rate, channels=1, dtype="float32", device=device, callback=self._callback
            )

        try:
            return opened(rate), rate
        except Exception:
            if device is None:
                raise
            own = int(sd.query_devices(device, "output")["default_samplerate"])
            if own == rate:
                raise
            return opened(own), own

    def _close_if_quiet(self) -> None:
        """Close the output once nothing is read, nothing waits and it has been quiet."""
        with self._output_lock:
            if self._output is None or self._pending or self._buffered():
                return
            if self._clock() < max(self._hold_until, self._last_sound + QUIET_HOLD_S):
                return
            self._close_locked()

    def _close_output(self) -> None:
        with self._output_lock:
            self._close_locked()

    def _close_locked(self, *, wait: bool = True) -> None:
        """``wait`` false: a dead stream is closed on another thread (closing it may hang)."""
        stream, self._output = self._output, None
        if stream is None:
            return
        if not wait:
            closing = threading.Thread(target=self._close_stream, args=(stream,), name="audio-close")
            closing.daemon = True
            closing.start()
            return
        self._close_stream(stream)

    @staticmethod
    def _close_stream(stream) -> None:
        try:
            stream.abort()
            stream.close()
        except Exception:
            log.exception("Audio output not closed")
        finally:
            devices.closed()
        log.debug("Audio output closed")

    def _buffered(self) -> bool:
        with self._lock:
            return bool(self._buffer)

    def _callback(self, outdata, frames, time_info, status) -> None:
        self._last_pull = self._clock()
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
            signal = filled < frames and self._clock() < self._signal_until
            if signal:
                start, self._signal_samples = self._signal_samples, self._signal_samples + frames - filled
        out[filled:] = self._tone(start, frames - filled) if signal else 0
        if filled:  # the tone is not counted: inaudible to the microphone, not an echo
            self._last_sound = self._clock()

    def _start_signal(self, until: float) -> None:
        if self.wake_signal is None:
            return
        with self._lock:
            if self._clock() >= self._signal_until:
                self._signal_samples = 0  # a new tone: fade in
            self._signal_until = max(self._signal_until, until)

    def _tone(self, start: int, count: int) -> np.ndarray:
        hz, db = self.wake_signal
        rate = self._rate
        n = np.arange(start, start + count, dtype=np.float64)
        fade = np.minimum(1.0, n / (SIGNAL_FADE_S * rate))
        return (10 ** (db / 20) * fade * np.sin(2 * np.pi * hz * n / rate)).astype(np.float32)
