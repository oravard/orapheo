import time
from typing import ClassVar

import numpy as np
import pytest

from aivoicecontrol.audio import SAMPLE_RATE, read_wav, to_wav_bytes
from aivoicecontrol.audio.capture import CaptureError


def test_wav_roundtrip(tmp_path):
    t = np.arange(SAMPLE_RATE, dtype=np.float32) / SAMPLE_RATE
    audio = 0.5 * np.sin(2 * np.pi * 440 * t).astype(np.float32)
    path = tmp_path / "a.wav"
    path.write_bytes(to_wav_bytes(audio))
    back = read_wav(path)
    assert back.dtype == np.float32
    assert back.shape == audio.shape
    assert np.max(np.abs(back - audio)) < 1e-3


def test_clipping(tmp_path):
    path = tmp_path / "a.wav"
    path.write_bytes(to_wav_bytes(np.array([2.0, -2.0], dtype=np.float32)))
    back = read_wav(path)
    assert back[0] == pytest.approx(1.0, abs=1e-3)
    assert back[1] == pytest.approx(-1.0, abs=1e-3)


def test_rejects_wrong_format(tmp_path):
    import wave

    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\0\0\0\0")
    with pytest.raises(ValueError, match="expected 16000 Hz mono"):
        read_wav(path)


def test_resample_keeps_duration_and_filters_aliasing():
    from aivoicecontrol.audio.wav import resample

    t = np.arange(48000) / 48000
    x = (0.5 * np.sin(2 * np.pi * 440 * t) + 0.3 * np.sin(2 * np.pi * 12000 * t)).astype(np.float32)
    y = resample(x, 48000)
    assert y.dtype == np.float32 and y.size == 16000
    spectrum = np.abs(np.fft.rfft(y))
    freqs = np.fft.rfftfreq(y.size, 1 / 16000)
    assert freqs[spectrum.argmax()] == 440
    assert spectrum[np.abs(freqs - 4000).argmin()] < spectrum.max() * 1e-3  # 12 kHz not folded to 4 kHz


def test_recorder_falls_back_to_native_rate(monkeypatch):
    import sys
    import types

    from aivoicecontrol.audio.capture import Recorder

    opened = []

    class FakeStream:
        def __init__(self, samplerate, callback, **kw):
            if samplerate != 48000:
                raise RuntimeError("Invalid sample rate")
            opened.append(samplerate)
            self.callback = callback

        def start(self):
            self.callback(np.ones((48000, 1), dtype=np.float32), 48000, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    fake = types.SimpleNamespace(
        InputStream=FakeStream, query_devices=lambda device, kind: {"default_samplerate": 48000.0}
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = Recorder("USB mic")
    rec.start()
    audio = rec.stop()
    assert opened == [48000]
    assert abs(audio.size - 16000) <= 16


# --- microphone kept open ----------------------------------------------------------------------


class OpenStream:
    """Stream fed by hand: ``feed(value, n)`` delivers n samples of ``value``."""

    instances: ClassVar[list] = []

    def __init__(self, samplerate, callback, **kw):
        self.callback, self.active, self.closed = callback, False, False
        OpenStream.instances.append(self)

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True

    def feed(self, value, n=1600):
        self.callback(np.full((n, 1), value, dtype=np.float32), n, None, None)


@pytest.fixture
def open_mic(monkeypatch):
    import sys
    import types

    from aivoicecontrol.audio.capture import Recorder

    OpenStream.instances = []
    fake = types.SimpleNamespace(InputStream=OpenStream, query_devices=lambda device, kind: {})
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    clock = Clock()
    rec = Recorder(keep_open=True, preroll_s=0.25, watchdog=False, clock=clock)  # 4000 samples at 16 kHz
    rec.clock = clock
    rec.warm_up()
    return rec


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_kept_open_capture_starts_with_the_last_moments(open_mic):
    rec = open_mic
    (stream,) = OpenStream.instances
    for value in (1, 2, 3, 4):  # 1600 samples each: only the last 0.25 s are kept (3 blocks)
        stream.feed(value)
    rec.start()
    stream.feed(9)
    audio = rec.stop()
    assert list(np.unique(audio, return_counts=True)[1]) == [1600, 1600, 1600, 1600]
    assert audio[0] == 2 and audio[-1] == 9
    assert rec.is_open and stream.active  # the microphone stays open


def test_next_capture_does_not_repeat_the_previous_one(open_mic):
    rec = open_mic
    (stream,) = OpenStream.instances
    rec.start()
    stream.feed(5)
    rec.stop()
    stream.feed(6, 800)  # between the two captures
    rec.start()
    stream.feed(7)
    audio = rec.stop()
    assert 5 not in audio and audio[0] == 6 and audio.size == 2400


def test_closed_while_paused_and_reopened(open_mic):
    rec = open_mic
    first = OpenStream.instances[0]
    rec.close()
    assert first.closed and not rec.is_open
    rec.open()
    assert len(OpenStream.instances) == 2 and rec.is_open


def test_stopped_stream_is_reopened_at_the_next_capture(open_mic):
    rec = open_mic
    OpenStream.instances[0].active = False  # microphone unplugged
    rec.start()
    assert len(OpenStream.instances) == 2
    OpenStream.instances[1].feed(1)
    assert rec.stop().size == 1600


def test_stream_delivering_only_zeros_is_reopened(open_mic):
    """After a suspend, PipeWire's JACK stream stays active but only receives zeros."""
    rec = open_mic
    first = OpenStream.instances[0]
    first.feed(0.01)
    rec.clock.t += 1.0
    first.feed(0.0)
    assert not rec.check()  # 1 s of zeros: still waiting
    rec.start()  # a capture in progress goes on in the new stream
    first.feed(0.0)
    rec.clock.t += 1.5
    first.feed(0.0)
    assert rec.check()
    assert first.closed and len(OpenStream.instances) == 2 and rec.is_open
    OpenStream.instances[1].feed(0.02)
    audio = rec.stop()
    assert audio[-1] == np.float32(0.02) and audio.size == 1600 * 5  # with the last moments


def test_reopening_without_effect_is_tried_less_and_less_often(open_mic):
    rec = open_mic
    reopened = []
    for _ in range(40):  # 20 s of zeros (microphone muted in the system)
        OpenStream.instances[-1].feed(0.0)
        rec.clock.t += 0.5
        if rec.check():
            reopened.append(rec.clock.t)
    assert [t - 100.0 for t in reopened] == [2.0, 6.0, 14.0]  # after 2 s, then 4 s, 8 s…
    OpenStream.instances[-1].feed(0.3)  # sound again: back to the short delay
    assert not rec.check()
    rec.clock.t += 2.0
    assert rec.check()


def test_stream_delivering_nothing_is_reopened(open_mic):
    rec = open_mic
    OpenStream.instances[0].feed(0.01)
    rec.clock.t += 2.5  # no audio block at all
    assert rec.check() and len(OpenStream.instances) == 2


def _fail_openings(n):
    """The next ``n`` openings fail, like PipeWire's JACK right after a resume."""
    import sys

    left = [n]

    def stream(*args, **kw):
        if left[0] > 0:
            left[0] -= 1
            raise RuntimeError("Unanticipated host error [PaErrorCode -9999]")
        return OpenStream(*args, **kw)

    sys.modules["sounddevice"].InputStream = stream
    return left


def test_failed_reopening_after_a_suspend_is_tried_again(open_mic):
    """9 December 2026: the deaf stream was closed, the new one failed to open (PipeWire not
    ready after the resume), and nothing tried again: standby listening deaf until a key press."""
    rec = open_mic
    OpenStream.instances[0].feed(0.0)
    rec.clock.t += 2.5
    left = _fail_openings(3)
    assert not rec.check() and not rec.is_open  # closed, not opened again
    tries = []
    for _ in range(16):
        rec.clock.t += 0.5
        if rec.check():
            tries.append(rec.clock.t)
    assert left == [0] and rec.is_open and len(OpenStream.instances) == 2
    assert [t - 102.5 for t in tries] == [7.0]  # tried after 1 s, then 2 s, then 4 s: opened
    OpenStream.instances[1].feed(0.02)
    assert not rec.check()  # it delivers sound: left alone


def test_failed_opening_is_tried_again_until_closed(open_mic):
    rec = open_mic
    rec.close()
    _fail_openings(1)
    with pytest.raises(CaptureError):
        rec.open()
    assert not rec.is_open
    rec.clock.t += 1.0
    assert rec.check() and rec.is_open
    rec.close()
    _fail_openings(5)
    rec.clock.t += 10.0
    assert not rec.check()  # closed on purpose (pause): not reopened


def test_watchdog_thread_keeps_trying_while_the_microphone_is_wanted(monkeypatch):
    import sys
    import types

    from aivoicecontrol.audio import capture

    monkeypatch.setattr(capture, "WATCH_INTERVAL_S", 0.01)
    fake = types.SimpleNamespace(InputStream=OpenStream, query_devices=lambda device, kind: {})
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = capture.Recorder(keep_open=True)
    rec.open()
    left = _fail_openings(2)
    with rec._lock:
        rec._close_stream()  # as the watchdog does before opening a deaf stream again
        rec._opening_failed(rec._clock())
    thread = rec._watchdog
    deadline = time.monotonic() + 2.0
    while not rec.is_open and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rec.is_open and left == [0] and thread.is_alive()
    rec.close()
    thread.join(1.0)
    assert not thread.is_alive()


def test_watchdog_thread_ends_when_the_microphone_closes(monkeypatch):
    import sys
    import types

    from aivoicecontrol.audio import capture

    monkeypatch.setattr(capture, "WATCH_INTERVAL_S", 0.01)
    fake = types.SimpleNamespace(InputStream=OpenStream, query_devices=lambda device, kind: {})
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = capture.Recorder(keep_open=True)
    rec.open()
    thread = rec._watchdog
    assert thread is not None and thread.is_alive()
    rec.close()
    thread.join(1.0)
    assert not thread.is_alive() and rec._watchdog is None
