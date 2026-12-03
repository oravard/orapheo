import numpy as np
import pytest

import aivoicecontrol.audio.capture as capture
import aivoicecontrol.dictation.vad as vad
import aivoicecontrol.platform as platform
import aivoicecontrol.stt as stt
from aivoicecontrol.config import Config
from aivoicecontrol.dictation.pipeline import Stage
from aivoicecontrol.dictation.service import DictationService, engine_reusable
from aivoicecontrol.dictation.timings import read_log


class FakeEngine:
    name = label = "fake"

    def __init__(self):
        self.loads = 0

    def load(self):
        self.loads += 1

    def transcribe(self, audio, *, prompt=None):
        return "bonjour point"


class FakeHotkey:
    def start(self, on_start, on_finish, on_cancel):
        self.on_start, self.on_finish, self.on_cancel = on_start, on_finish, on_cancel

    def stop(self):
        pass


class FakeInjector:
    def __init__(self):
        self.typed = []
        self.closed = False

    def type_text(self, text):
        self.typed.append(text)

    def close(self):
        self.closed = True


class FakeRecorder:
    def __init__(self, device=None, max_duration_s=300):
        self.recording = False

    def warm_up(self):
        pass

    def start(self):
        self.recording = True

    def stop(self):
        self.recording = False
        return np.ones(16000, dtype=np.float32)

    def cancel(self):
        self.recording = False


@pytest.fixture
def fakes(monkeypatch):
    made = {"engine": FakeEngine(), "hotkey": FakeHotkey(), "injector": FakeInjector()}
    monkeypatch.setattr(stt, "create_engine", lambda config: made["engine"])
    monkeypatch.setattr(platform, "create_hotkey", lambda config: made["hotkey"])
    monkeypatch.setattr(platform, "create_text_injector", lambda config: made["injector"])
    monkeypatch.setattr(capture, "Recorder", FakeRecorder)
    monkeypatch.setattr(vad, "warm_up", lambda: None)
    return made


def run_dictation(service, hotkey):
    hotkey.on_start()
    hotkey.on_finish()
    service.pipeline.stop()  # drain the worker queue


def test_service_types_formatted_text(fakes):
    statuses = []
    service = DictationService(Config(), statuses.append)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    run_dictation(service, fakes["hotkey"])
    assert fakes["injector"].typed == ["Bonjour. "]
    assert statuses[-1].stage is Stage.TYPED
    service.stop()
    assert fakes["injector"].closed
    (row,) = read_log()  # timings logged, without the text
    assert row["chars"] == "8" and "Bonjour" not in str(row)


def test_paused_service_ignores_the_hotkey(fakes):
    statuses = []
    service = DictationService(Config(), statuses.append)
    service.load()
    service.start()
    service.set_paused(True)
    run_dictation(service, fakes["hotkey"])
    assert statuses == [] and fakes["injector"].typed == []


def test_given_engine_is_not_reloaded(fakes):
    engine = FakeEngine()
    service = DictationService(Config(), lambda s: None, engine=engine)
    service.load()
    assert service.engine is engine and engine.loads == 0


def test_punctuation_switch():
    service = DictationService(Config(), lambda s: None)
    service.set_punctuation("auto")
    assert service.punctuation == "auto" and service.formatter.punctuation == "auto"


def test_engine_reusable_only_for_same_transcription_settings():
    a, b = Config(), Config()
    b.dictation.vocabulary = ["x"]
    b.hotkey.dictation_key = "KEY_PAUSE"
    assert engine_reusable(a, b)
    b.stt.model = "small"
    assert not engine_reusable(a, b)
    c = Config()
    c.language = "en"
    assert not engine_reusable(a, c)
