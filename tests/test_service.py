import time
from typing import ClassVar

import numpy as np
import pytest

import aivoicecontrol.agent.runner as runner
import aivoicecontrol.audio.capture as capture
import aivoicecontrol.dictation.service as service_module
import aivoicecontrol.dictation.vad as vad
import aivoicecontrol.platform as platform
import aivoicecontrol.stt as stt
from aivoicecontrol.agent.agent import AgentResult
from aivoicecontrol.config import Config
from aivoicecontrol.dictation.pipeline import Stage
from aivoicecontrol.dictation.service import DictationService, engine_reusable
from aivoicecontrol.dictation.timings import read_log


class FakeEngine:
    name = label = "fake"

    def __init__(self):
        self.loads = 0
        self.text = "bonjour point"

    def load(self):
        self.loads += 1

    def transcribe(self, audio, *, prompt=None):
        return self.text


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


class FakeRunner:
    instances: ClassVar[list["FakeRunner"]] = []

    def __init__(self, config, *, confirm=None, on_event=None):
        self.confirm, self.submitted = confirm, []
        self.started = self.stopped = False
        FakeRunner.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def submit(self, request, done, voice=None):
        self.submitted.append(request)
        self.voice = voice
        done(AgentResult(request, answer="C'est ouvert.", voice=voice))


class FakeRecorder:
    def __init__(self, device=None, max_duration_s=300, **options):
        self.options = options
        self.recording = False
        self.starts = 0

    def warm_up(self):
        pass

    def start(self):
        self.recording = True
        self.starts += 1

    def stop(self):
        self.recording = False
        return np.ones(16000, dtype=np.float32)

    def cancel(self):
        self.recording = False

    def drop_preroll(self):
        self.preroll_dropped = getattr(self, "preroll_dropped", 0) + 1

    def open(self):
        self.opened = getattr(self, "opened", 0) + 1

    def close(self):
        self.recording = False
        self.closed = getattr(self, "closed", 0) + 1


@pytest.fixture
def fakes(monkeypatch):
    made = {
        "engine": FakeEngine(),
        "hotkey": FakeHotkey(),
        "command_hotkey": FakeHotkey(),
        "injector": FakeInjector(),
    }
    FakeRunner.instances = []
    monkeypatch.setattr(stt, "create_engine", lambda config: made["engine"])
    monkeypatch.setattr(
        platform, "create_hotkey", lambda config, key=None: made["command_hotkey" if key else "hotkey"]
    )
    monkeypatch.setattr(runner, "AgentRunner", FakeRunner)
    monkeypatch.setattr(service_module, "COMMAND_START_DELAY_S", 0)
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
    recorder = service.pipeline.recorder
    assert recorder.closed == 1  # the microphone is closed while paused
    run_dictation(service, fakes["hotkey"])
    assert statuses == [] and fakes["injector"].typed == []
    service.set_paused(False)
    assert recorder.opened == 1
    assert recorder.options == {"keep_open": True, "preroll_s": 0.5}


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


def loaded(statuses, config=None):
    service = DictationService(config or Config(), statuses.append)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    return service


def test_voice_command_goes_to_the_agent(fakes):
    statuses = []
    service = loaded(statuses)
    fakes["engine"].text = "Ouvre le projet AIVoiceControl."
    run_dictation(service, fakes["command_hotkey"])
    (agent,) = FakeRunner.instances
    assert agent.started and agent.submitted == ["Ouvre le projet AIVoiceControl."]
    assert agent.voice == {
        "heard": "Ouvre le projet AIVoiceControl.",
        "audio_s": 1.0,
        "speech_s": 1.0,
        "stt_s": 0.0,
    }
    assert fakes["injector"].typed == []
    stages = [s.stage for s in statuses]
    assert stages == [Stage.LISTENING, Stage.PROCESSING, Stage.REQUEST, Stage.ANSWER]
    answer = statuses[-1]
    assert answer.command and answer.text == "C'est ouvert."
    assert answer.message == "C'est ouvert.\nAucune action effectuée."
    assert answer.raw == "Ouvre le projet AIVoiceControl."
    assert read_log() == []  # commands are not in the dictation latency log
    service.stop()
    assert agent.stopped


def test_answers_are_read_aloud(fakes, speakers):
    service = loaded([])
    (speaker,) = speakers
    run_dictation(service, fakes["command_hotkey"])
    assert speaker.said == ["C'est ouvert."]
    recorder = service.pipeline.recorder
    stops = speaker.stops  # each key press stops the reading
    speaker.sounding = True  # the user speaks over the answer
    fakes["hotkey"].on_start()
    assert speaker.stops == stops + 1 and recorder.preroll_dropped == 1
    fakes["hotkey"].on_finish()
    service.pipeline.stop()
    speaker.sounding = False
    fakes["hotkey"].on_start()  # silence: the last moments are kept
    assert speaker.stops == stops + 2 and recorder.preroll_dropped == 1
    fakes["hotkey"].on_finish()
    service.pipeline.stop()
    service.set_paused(True)
    assert speaker.stops == stops + 3
    service.stop()
    assert speaker.closed


def late_answers(monkeypatch, delay=0.05):
    pending = []
    monkeypatch.setattr(FakeRunner, "submit", lambda self, request, done, voice=None: pending.append(done))
    config = Config()
    config.tts.filler_delay_s = delay
    return pending, config


def test_waiting_sentence_when_the_answer_is_late(fakes, speakers, monkeypatch):
    pending, config = late_answers(monkeypatch)
    service = loaded([], config)
    (speaker,) = speakers
    run_dictation(service, fakes["command_hotkey"])
    time.sleep(0.2)
    assert len(speaker.fillers) == 1 and speaker.said == []
    pending.pop()(AgentResult("x", answer="Voilà."))
    assert speaker.said == ["Voilà."]
    service.stop()


def test_no_waiting_sentence_when_answered_in_time(fakes, speakers):
    config = Config()
    config.tts.filler_delay_s = 0.05
    service = loaded([], config)
    run_dictation(service, fakes["command_hotkey"])  # FakeRunner answers at once
    time.sleep(0.2)
    assert speakers[0].fillers == [] and speakers[0].said == ["C'est ouvert."]
    service.stop()


def test_no_waiting_sentence_over_the_user(fakes, speakers, monkeypatch):
    _pending, config = late_answers(monkeypatch)
    service = loaded([], config)
    run_dictation(service, fakes["command_hotkey"])
    fakes["hotkey"].on_start()  # the user speaks again
    time.sleep(0.2)
    assert speakers[0].fillers == []
    service.stop()


def test_no_waiting_sentence_over_a_confirmation(fakes, speakers, monkeypatch):

    _pending, config = late_answers(monkeypatch)
    asked = []
    service = DictationService(config, lambda s: None, confirm=lambda *args: asked.append(args))
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    run_dictation(service, fakes["command_hotkey"])
    FakeRunner.instances[0].confirm("jette a.txt", "action", "tool")
    time.sleep(0.2)
    assert asked == [("jette a.txt", "action", "tool")] and speakers[0].fillers == []
    service.stop()


def test_reading_aloud_switched_off_and_on(fakes, speakers):
    config = Config()
    config.tts.enabled = False
    service = loaded([], config)
    assert service.speaker is None and speakers == []
    assert service.set_speech(True) == "" and service.speaker is speakers[0]
    service.set_speech(False)
    assert service.speaker is None and speakers[0].closed
    service.stop()


def test_reading_aloud_not_installed(fakes, speakers, monkeypatch):
    from aivoicecontrol.tts import pocket

    monkeypatch.setattr(pocket, "available", lambda: False)
    service = loaded([])
    assert service.speaker is None
    assert "non installée" in service.set_speech(True)
    service.stop()


def test_one_capture_at_a_time(fakes):
    statuses = []
    service = loaded(statuses)
    dictation, command = fakes["hotkey"], fakes["command_hotkey"]
    dictation.on_start()
    command.on_start()  # ignored: the microphone is taken
    command.on_finish()
    dictation.on_finish()
    service.pipeline.stop()
    assert fakes["injector"].typed == ["Bonjour. "]
    assert FakeRunner.instances[0].submitted == []
    assert service.pipeline.recorder.starts == 1


def test_command_key_typing_a_capital_never_opens_the_microphone(fakes, monkeypatch):
    monkeypatch.setattr(service_module, "COMMAND_START_DELAY_S", 0.05)
    statuses = []
    service = loaded(statuses)
    command = fakes["command_hotkey"]
    command.on_start()
    command.on_cancel()  # Shift+letter: cancelled before the delay
    time.sleep(0.1)
    assert service.pipeline.recorder.starts == 0 and statuses == []
    command.on_start()  # held: the microphone opens after the delay
    time.sleep(0.1)
    assert service.pipeline.recorder.recording
    command.on_finish()
    service.pipeline.stop()
    assert FakeRunner.instances[0].submitted == ["bonjour point"]
    service.stop()


def test_command_key_disabled(fakes):
    config = Config()
    config.hotkey.command_key = ""
    service = loaded([], config)
    assert service.agent is None and FakeRunner.instances == []
    service.stop()
