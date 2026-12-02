from pathlib import Path

import numpy as np
import pytest

from aivoicecontrol.dictation.prompt import build_prompt
from aivoicecontrol.dictation.vad import trim_silence

AUDIO = Path(__file__).parent / "corpus" / "audio"


def test_dictee_prompt_has_spelled_punctuation_and_vocabulary():
    prompt = build_prompt("fr", "dictee", ["AIVoiceControl", " pytest ", ""])
    assert "virgule" in prompt and "point d'interrogation" in prompt
    assert prompt.endswith("AIVoiceControl pytest")
    assert "," not in prompt and "?" not in prompt  # no symbols: they would leak into the style


def test_auto_prompt_only_when_vocabulary():
    assert build_prompt("fr", "auto", []) is None
    assert build_prompt("fr", "auto", ["VS Code", "pytest"]) == "VS Code, pytest."


def test_unknown_language_dictee_falls_back_to_vocabulary():
    assert build_prompt("xx", "dictee", []) is None
    assert build_prompt("xx", "dictee", ["foo"]) == "foo"


def test_vad_on_digital_silence_returns_empty():
    assert trim_silence(np.zeros(16000 * 3, dtype=np.float32)).size == 0


def test_vad_on_empty_input():
    assert trim_silence(np.zeros(0, dtype=np.float32)).size == 0


def _wav(name):
    path = AUDIO / name
    if not path.exists():
        pytest.skip("personal corpus recordings not available")
    from aivoicecontrol.audio import read_wav

    return read_wav(path)


def test_vad_on_recorded_silence_returns_empty():
    assert trim_silence(_wav("sil-01_take1.wav")).size < 16000 * 0.2


def test_vad_keeps_speech_and_drops_long_pause():
    audio = _wav("pause-01_take1.wav")  # sentence with a ~5 s pause in the middle
    speech = trim_silence(audio)
    assert 16000 * 2 < speech.size < audio.size - 16000 * 3
