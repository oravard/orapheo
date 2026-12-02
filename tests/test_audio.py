import numpy as np
import pytest

from aivoicecontrol.audio import SAMPLE_RATE, read_wav, to_wav_bytes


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
