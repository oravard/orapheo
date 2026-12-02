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
