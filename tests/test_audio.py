import time
from typing import ClassVar

import numpy as np
import pytest

from orapheo.audio import SAMPLE_RATE, read_wav, to_wav_bytes
from orapheo.audio.capture import CaptureError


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
    from orapheo.audio.wav import resample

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

    from orapheo.audio.capture import Recorder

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

    from orapheo.audio.capture import Recorder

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

    from orapheo.audio import capture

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

    from orapheo.audio import capture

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


# --- devices: one entry per microphone, list read again ----------------------------------------


def _windows_sd(entries, *, on_open=None):
    """A sounddevice with Windows' interfaces; ``entries``: (interface, name) of input devices."""
    import types

    apis = ["MME", "Windows DirectSound", "Windows WASAPI", "Windows WDM-KS"]
    state = types.SimpleNamespace(entries=list(entries), reads=0, opened=[])

    def query_devices(device=None, kind=None):
        rows = [{"name": n, "hostapi": apis.index(a), "max_input_channels": 1} for a, n in state.entries]
        return rows if device is None else {"default_samplerate": 16000.0}

    def stream(samplerate, callback, device=None, **kw):
        if on_open:
            on_open(state, device)
        state.opened.append(device)
        return OpenStream(samplerate, callback)

    def reinit():
        state.reads += 1

    fake = types.SimpleNamespace(
        query_hostapis=lambda: [{"name": a} for a in apis],
        query_devices=query_devices,
        InputStream=stream,
        _terminate=lambda: None,
        _initialize=reinit,
    )
    return fake, state


RAZER = "Microphone (Razer Seiren V3 Mini)"
CONSOLE = [
    ("MME", "Mappeur de sons Microsoft - Input"),
    ("MME", RAZER[:31]),
    ("Windows DirectSound", "Pilote de capture audio principal"),
    ("Windows DirectSound", RAZER),
    ("Windows WASAPI", RAZER),
    ("Windows WDM-KS", RAZER),
]


def test_windows_microphones_offered_once_and_opened_through_one_interface(monkeypatch):
    """16 December 2026, Windows PC loulou: the Razer was offered three times, and none of them
    opened (its name matched several devices: sounddevice gave « Invalid device »)."""
    import sys

    from orapheo.audio import devices

    fake, _ = _windows_sd(CONSOLE)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    assert devices.microphone_names() == [RAZER]
    assert devices.find_input(RAZER) == 1  # MME, its name cut at 31 characters
    assert devices.find_input(RAZER[:31]) == 1  # a name saved from the old list
    assert devices.find_input("Seiren") == 1  # part of a name
    assert devices.find_input(None) is None and devices.find_input(3) == 3
    remote = [(a, n) for a, n in CONSOLE if a == "Windows WDM-KS"] + [
        ("MME", "Sortie audio de l'ordinateur di"),
        ("Windows WASAPI", "Sortie audio de l'ordinateur distant"),
    ]  # a remote desktop session: the microphone is only seen through WDM-KS
    fake, _ = _windows_sd(remote)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    assert devices.find_input(RAZER) is None  # the default microphone: the remote computer's
    assert devices.microphone_names() == ["Sortie audio de l'ordinateur distant"]


def test_the_device_list_is_read_again_when_the_microphone_fails_to_open(monkeypatch):
    """16 December 2026, after a suspend: every microphone gave « Invalid device » or « A device
    ID has been used that is out of range » until the assistant was restarted (PortAudio's list
    read at its start, the USB microphone back as a new device)."""
    import sys

    from orapheo.audio import devices
    from orapheo.audio.capture import Recorder

    def stale_until_read_again(state, device):
        if state.reads == 0:
            raise RuntimeError("Error opening InputStream: Invalid device [PaErrorCode -9996]")

    fake, state = _windows_sd(CONSOLE, on_open=stale_until_read_again)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(devices, "_open", 0)
    monkeypatch.setattr(devices, "_refreshed_at", -1e9)
    rec = Recorder(RAZER, keep_open=True, watchdog=False)
    rec.open()
    assert state.reads == 1 and state.opened == [1] and devices._open == 1
    rec.close()
    assert devices._open == 0


def test_the_device_list_is_not_read_again_while_a_stream_is_open(monkeypatch):
    import sys

    from orapheo.audio import devices

    fake, state = _windows_sd(CONSOLE)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(devices, "_open", 0)
    monkeypatch.setattr(devices, "_refreshed_at", -1e9)
    clock = Clock()
    devices.opened()  # the voice speaking: reading the list again would close its stream
    assert not devices.refresh(clock)
    devices.closed()
    assert devices.refresh(clock) and state.reads == 1
    clock.t += 1.0
    assert not devices.refresh(clock)  # not again at once
    clock.t += devices.REFRESH_MIN_S
    assert devices.refresh(clock) and state.reads == 2


def test_a_click_as_the_stream_opens_does_not_bring_reopening_back_to_short_delays(open_mic):
    """16 December 2026, remote desktop session: each new stream gave a click, then zeros; the
    click counted as sound and the stream was reopened every 3 s, never less often."""
    rec = open_mic
    reopened = []
    for _ in range(40):
        stream = OpenStream.instances[-1]
        if not getattr(stream, "clicked", False):
            stream.clicked = True
            rec.clock.t += 0.05
            stream.feed(0.001, 16)  # the click as it opens
        stream.feed(0.0)
        rec.clock.t += 0.45
        if rec.check():
            reopened.append(round(rec.clock.t - 100.0, 2))
    assert reopened == [2.3, 6.4, 14.55]  # after 2 s, then 4 s, 8 s… (checked every 0.5 s)


def test_zeros_of_a_remote_desktop_microphone_leave_the_stream_open(open_mic, monkeypatch):
    """Its microphone gives exact zeros until the remote computer sends its sound, which it
    starts once the stream is open: reopening it would stop it again."""
    from orapheo.audio import devices

    monkeypatch.setattr(devices, "remote_session", lambda: True)
    rec = open_mic
    for _ in range(20):
        OpenStream.instances[-1].feed(0.0)
        rec.clock.t += 0.5
        assert not rec.check()
    rec.clock.t += 2.5  # no audio block at all: opened again
    assert rec.check() and len(OpenStream.instances) == 2


def _outputs(monkeypatch, names, platform="linux"):
    import sys
    import types

    from orapheo.audio import devices

    listed = [
        {"name": name, "hostapi": api, "max_output_channels": 2, "max_input_channels": 0}
        for name, api in names
    ]

    def query_devices(name=None, kind=None):
        if name is None:
            return listed
        found = [d for d in listed if name in d["name"]]
        if len(found) != 1:
            raise ValueError("none or several")
        return found[0]

    fake = types.SimpleNamespace(
        query_devices=query_devices,
        query_hostapis=lambda: [{"name": n} for n in ("MME", "Windows DirectSound", "Windows WASAPI")],
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(devices.sys, "platform", platform)
    return devices


def test_outputs_offered(monkeypatch):
    devices = _outputs(
        monkeypatch,
        [("HDA NVidia: HDMI 0 (hw:0,3)", 0), ("hdmi", 0), ("pipewire", 0), ("default", 0),
         ("Speaker", 1), ("HDMI / DisplayPort 1", 1), ("PortAudio", 1)],
    )  # fmt: skip
    assert devices.output_names() == ["Speaker", "HDMI / DisplayPort 1"]
    assert devices.find_output("Speaker") == "Speaker"
    assert devices.find_output("Headphones unplugged") is None  # the default one, not silence
    assert devices.find_output(None) is None


def test_outputs_offered_once_on_windows(monkeypatch):
    names = [("Haut-parleurs (Razer Seiren V3 Mi", 0), ("Haut-parleurs (Razer Seiren V3 Mini)", 1),
             ("Haut-parleurs (Razer Seiren V3 Mini)", 2)]  # fmt: skip
    devices = _outputs(monkeypatch, names, "win32")
    assert devices.output_names() == ["Haut-parleurs (Razer Seiren V3 Mini)"]
    assert devices.find_output("Haut-parleurs (Razer Seiren V3 Mini)") == 1
