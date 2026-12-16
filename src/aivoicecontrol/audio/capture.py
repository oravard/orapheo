"""Microphone capture (PortAudio via sounddevice).

Two ways of working:

- ``keep_open`` (default of the service): the input stream stays open between captures, and
  the last ``preroll_s`` seconds are kept in memory so that a capture also holds what was said
  just before the key press. Opening a microphone wakes up its sound chip: Linux puts it to
  sleep after a second of silence (``snd_hda_intel power_save``) and PipeWire suspends idle
  sources; the first part of a phrase was lost on each key press. Outside a capture, the
  audio is only kept in that small buffer, overwritten continuously, never written anywhere.
- otherwise, the stream is opened only while a capture is in progress.

A *listener* (standby listening, :mod:`aivoicecontrol.wake`) may receive the audio outside the
captures; it must return at once (it runs on the audio thread).

An open stream is watched: one that delivers nothing, or only exact zeros (a real microphone
always has some noise), is opened again. After a suspend, the stream opened through PipeWire's
JACK still says it is active but only receives zeros: its input is no longer connected to the
microphone, and only a new stream is. Right after the resume, PipeWire may not be ready yet and
the new stream fail to open: the watchdog keeps trying (1 s, then 2 s, 4 s… later) as long as
the microphone is meant to be open, instead of leaving standby listening deaf until a key press.
Before opening a deaf stream again, and when an opening fails, the list of devices is read
again (:func:`aivoicecontrol.audio.devices.refresh`): under Windows, a USB microphone comes back
from a suspend as a new device, unknown to the list PortAudio read at its start.
"""

from __future__ import annotations

import collections
import logging
import threading
import time
from collections.abc import Callable

import numpy as np

from aivoicecontrol.audio import devices
from aivoicecontrol.audio.wav import SAMPLE_RATE, resample

log = logging.getLogger(__name__)

DEAF_S = 2.0  # an open stream without any sound for this long is opened again
MAX_RETRY_S = 60.0  # reopening did not help (microphone muted…): tried again less and less often
WATCH_INTERVAL_S = 1.0


class CaptureError(RuntimeError):
    """The microphone could not be opened."""


class Recorder:
    def __init__(
        self,
        device: str | int | None = None,
        *,
        sample_rate: int = SAMPLE_RATE,
        max_duration_s: float = 300,
        keep_open: bool = False,
        preroll_s: float = 0.0,
        watchdog: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``watchdog``: a thread reopens a stream gone deaf (see :meth:`check`)."""
        self.device = device
        self.sample_rate = sample_rate
        self.max_duration_s = max_duration_s
        self.keep_open = keep_open
        self.preroll_s = preroll_s if keep_open else 0.0
        self.max_samples = int(max_duration_s * sample_rate)
        self._preroll_samples = 0
        self._stream_rate = sample_rate  # rate the microphone is opened at (resampled on stop)
        self._stream = None
        self._capturing = False
        self._chunks: list[np.ndarray] = []
        self._count = 0
        self._preroll: collections.deque[np.ndarray] = collections.deque()
        self._preroll_count = 0
        self._listener: Callable[[np.ndarray, int], None] | None = None
        self._lock = threading.Lock()  # stream opening and closing
        self._audio_lock = threading.Lock()  # buffers, shared with the audio callback
        self._clock = clock
        self._watchdog_enabled = watchdog
        self._watchdog: threading.Thread | None = None
        self._opened_at = 0.0
        self._last_block = 0.0  # clock time of the last audio block
        self._last_sound = 0.0  # ... of the last block that was not only zeros
        self._retry_s = DEAF_S
        self._wanted = False  # keep_open: the microphone is meant to be open (opened, not closed)
        self._failed_at: float | None = None  # last failed opening, tried again by the watchdog
        self._open_retry_s = WATCH_INTERVAL_S

    @property
    def recording(self) -> bool:
        return self._capturing

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    # --- stream --------------------------------------------------------------------------

    def open(self) -> None:
        """Open the microphone (``keep_open`` only; otherwise it opens with each capture).
        A stream that stopped by itself (microphone unplugged…) is opened again."""
        if self.keep_open:
            with self._lock:
                self._wanted = True
                try:
                    self._ensure_open()
                except CaptureError:
                    self._opening_failed(self._clock())
                    self._start_watchdog()  # tried again in the background
                    raise

    def close(self) -> None:
        """Close the microphone; a capture in progress is discarded."""
        with self._lock:
            self._wanted = False
            self._close_stream()
        with self._audio_lock:
            self._capturing = False
            self._chunks, self._count = [], 0
            self._clear_preroll()

    def _ensure_open(self) -> None:
        import sounddevice as sd

        if self._stream is not None:
            if getattr(self._stream, "active", True):
                return
            log.warning("Microphone stream stopped: opening it again")
            self._close_stream()
        try:
            stream = self._open_device(sd)
        except CaptureError:
            if not devices.refresh():  # a list read before a suspend…
                raise
            stream = self._open_device(sd)
        self._stream = stream
        self._opened_at = self._clock()
        self._failed_at, self._open_retry_s = None, WATCH_INTERVAL_S
        self._start_watchdog()

    def _start_watchdog(self) -> None:
        if self._watchdog_enabled and self._watchdog is None:
            self._watchdog = threading.Thread(target=self._watch, name="mic-watchdog", daemon=True)
            self._watchdog.start()

    def _opening_failed(self, now: float) -> None:
        """Next try after a short delay, doubled at each failure (up to ``MAX_RETRY_S``)."""
        if self._failed_at is not None:
            self._open_retry_s = min(self._open_retry_s * 2, MAX_RETRY_S)
        self._failed_at = now

    def _open_device(self, sd):
        try:
            device = devices.find_input(self.device)
        except Exception as exc:
            raise CaptureError(f"Cannot open microphone {self.device or '(default)'}: {exc}") from exc
        try:
            return self._open(sd, device, self._stream_rate)
        except Exception as exc:  # PortAudioError, invalid device…
            native = self._native_rate(sd, device)
            if native is None or native == self._stream_rate:
                raise CaptureError(f"Cannot open microphone {self.device or '(default)'}: {exc}") from exc
            # Some sources only run at their own rate (PipeWire through JACK: 48 kHz).
            log.info("Microphone opened at %d Hz, resampled to %d Hz", native, self.sample_rate)
            self._stream_rate = native
            try:
                return self._open(sd, device, native)
            except Exception as exc2:
                raise CaptureError(f"Cannot open microphone {self.device or '(default)'}: {exc2}") from exc2

    def _open(self, sd, device, rate: int):
        self.max_samples = int(self.max_duration_s * rate)
        self._preroll_samples = int(self.preroll_s * rate)
        stream = sd.InputStream(
            samplerate=rate, channels=1, dtype="float32", device=device, callback=self._callback
        )
        devices.opened()
        try:
            stream.start()
        except Exception:
            self._end(stream)
            raise
        return stream

    @staticmethod
    def _end(stream) -> None:
        try:
            stream.close()
        except Exception as exc:
            log.debug("Closing the microphone: %s", exc)
        finally:
            devices.closed()

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:  # the device may be gone
                log.debug("Stopping the microphone: %s", exc)
            self._end(stream)

    @staticmethod
    def _native_rate(sd, device) -> int | None:
        try:
            return int(sd.query_devices(device, "input")["default_samplerate"])
        except Exception:
            return None

    def _watch(self) -> None:
        """Watchdog thread: runs while a stream is open, or meant to be."""
        while True:
            time.sleep(WATCH_INTERVAL_S)
            with self._lock:
                if self._stream is None and not (self.keep_open and self._wanted):
                    self._watchdog = None
                    return
                self._check()

    def check(self) -> bool:
        """Open the stream again if it has delivered nothing, or only zeros, for ``DEAF_S``
        seconds, or if it is meant to be open but could not be opened. True when it was
        (re)opened. A capture in progress goes on in the new stream."""
        with self._lock:
            return self._check()

    def _check(self) -> bool:
        now = self._clock()
        if self._stream is None:
            return self.keep_open and self._wanted and self._retry_opening(now)
        # This stream has delivered sound for a while, not only a click as it opened (each new
        # stream of a remote desktop session did: reopened every 3 s, never tried less often).
        if self._last_sound - self._opened_at >= DEAF_S:
            self._retry_s = DEAF_S
        silent_s = now - max(self._last_sound, self._opened_at)
        if silent_s < DEAF_S:
            return False
        if now - self._opened_at < self._retry_s:  # just reopened, without effect yet
            return False
        stalled = now - max(self._last_block, self._opened_at) >= DEAF_S
        if not stalled and devices.remote_session():
            # The microphone of a remote desktop session gives exact zeros until the remote
            # computer sends its sound, which it starts only once the stream is open (16
            # December 2026): reopening it would stop it again.
            return False
        log.warning(
            "Microphone stream delivers %s for %.0f s (after a suspend?): opening it again",
            "nothing" if stalled else "only silence",
            silent_s,
        )
        self._close_stream()
        self._retry_s = min(self._retry_s * 2, MAX_RETRY_S)
        devices.refresh()  # after a suspend, the microphone may be a new device
        try:
            self._ensure_open()
        except CaptureError as exc:  # tried again by the watchdog (PipeWire not ready yet…)
            log.warning("%s", exc)
            self._failed_at, self._open_retry_s = None, WATCH_INTERVAL_S
            self._opening_failed(now)
            return False
        return True

    def _retry_opening(self, now: float) -> bool:
        if self._failed_at is not None and now - self._failed_at < self._open_retry_s:
            return False
        try:
            self._ensure_open()
        except CaptureError as exc:
            log.debug("%s", exc)
            self._opening_failed(now)
            return False
        log.warning("Microphone opened again")
        return True

    def set_listener(self, listener: Callable[[np.ndarray, int], None] | None) -> None:
        """Give the audio received outside the captures to ``listener(chunk, sample_rate)``."""
        self._listener = listener

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("Audio status: %s", status)
        chunk = indata[:, 0].copy()
        self._last_block = now = self._clock()
        if chunk.any():
            self._last_sound = now
        listener = self._listener
        if listener is not None and not self._capturing:
            listener(chunk, self._stream_rate)
        with self._audio_lock:
            if self._capturing:
                if self._count < self.max_samples:  # beyond the safety limit, audio is dropped
                    self._chunks.append(chunk)
                    self._count += len(chunk)
            elif self._preroll_samples:
                self._preroll.append(chunk)
                self._preroll_count += len(chunk)
                while self._preroll_count - len(self._preroll[0]) >= self._preroll_samples:
                    self._preroll_count -= len(self._preroll.popleft())

    def _clear_preroll(self) -> None:
        self._preroll.clear()
        self._preroll_count = 0

    def drop_preroll(self) -> None:
        """Forget the last moments: they hold the answer the speakers were reading."""
        with self._audio_lock:
            self._clear_preroll()

    # --- captures ------------------------------------------------------------------------

    def start(self) -> None:
        """Start a capture; with ``keep_open``, it begins with the audio of the last moments."""
        with self._lock:
            if self._capturing:
                return
            with self._audio_lock:  # before opening: the first audio blocks belong to the capture
                self._chunks = list(self._preroll)
                self._count = self._preroll_count
                self._clear_preroll()
                self._capturing = True
            try:
                self._ensure_open()
            except Exception:
                self._capturing = False
                raise

    def stop(self) -> np.ndarray:
        """End the capture and return its audio. Without ``keep_open``, the microphone closes."""
        with self._lock:
            with self._audio_lock:
                self._capturing = False
                chunks, self._chunks, self._count = self._chunks, [], 0
                self._clear_preroll()  # the next capture must not repeat the end of this one
            if not self.keep_open:
                self._close_stream()
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks)[: self.max_samples]
        if self._stream_rate != self.sample_rate:
            audio = resample(audio, self._stream_rate, self.sample_rate)
        return audio

    def cancel(self) -> None:
        """End the capture and discard its audio."""
        self.stop()

    def warm_up(self) -> None:
        """Open the microphone early: checks that it can be opened, and initializes PortAudio
        (the first opening takes ~0.3-0.4 s, during which speech would be lost). With
        ``keep_open``, it then stays open."""
        if self.keep_open:
            self.open()
        else:
            self.start()
            self.cancel()
