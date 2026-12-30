import concurrent.futures
import threading
import time
from typing import ClassVar

import numpy as np
import pytest

import orapheo.agent.runner as runner
import orapheo.audio.capture as capture
import orapheo.desktop.wayland as wayland
import orapheo.dictation.service as service_module
import orapheo.dictation.vad as vad
import orapheo.platform as platform
import orapheo.stt as stt
from orapheo.agent.agent import AgentResult
from orapheo.config import Config
from orapheo.dictation.pipeline import Stage
from orapheo.dictation.service import DictationService, engine_reusable
from orapheo.dictation.timings import read_log


class FakeEngine:
    name = label = "fake"

    def __init__(self):
        self.loads = 0
        self.text = "bonjour point"

    def load(self):
        self.loads += 1

    def transcribe(self, audio, *, prompt=None):
        return self.text

    def close(self):
        self.closed = True


class FakeHotkey:
    def start(self, on_start, on_finish, on_cancel, on_double_tap=None, on_other_key=None):
        self.on_start, self.on_finish, self.on_cancel = on_start, on_finish, on_cancel
        self.on_double_tap, self.on_other_key = on_double_tap, on_other_key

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

    def __init__(self, config, *, confirm=None, on_event=None, controls=None, indicator=None):
        self.confirm, self.submitted = confirm, []
        self.started = self.stopped = False
        FakeRunner.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    hold = False  # keep the requests: the test answers them (or takes them back)
    pending = 0
    busy = False

    def cancel(self):
        """« Laisse tomber »: the held request is answered as cancelled."""
        if not self.pending:
            return 0
        self.pending = 0
        self.done(AgentResult(self.submitted[-1], cancelled=True, voice=self.voice))
        return 1

    def submit(self, request, done, voice=None, ticket=None, desktop=""):
        self.submitted.append(request)
        self.voice, self.ticket, self.done, self.desktop = voice, ticket, done, desktop
        self.pending += self.hold
        if not self.hold:
            done(AgentResult(request, answer="C'est ouvert.", voice=voice))


class FakeWatcher:
    ready = False

    def start(self):
        pass

    def stop(self):
        pass


class FakeRecorder:
    def __init__(self, device=None, max_duration_s=300, **options):
        self.options = options
        self.keep_open = options.get("keep_open", False)
        self.recording = False
        self.starts = 0
        self.listener = None

    def set_listener(self, listener):
        self.listener = listener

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
    import orapheo.stt.local as local

    monkeypatch.setattr(local, "computes_float16", lambda: True)  # the dictation's model reused
    # never the user's desktop
    monkeypatch.setattr(wayland, "WindowWatcher", FakeWatcher)
    monkeypatch.setattr(wayland, "front_window", lambda watcher=None: None)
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


def dictations(service, hotkey, injector, texts):
    """One dictation per text, each typed before the next starts (the window checked first)."""
    engine = service.engine
    for text in texts:
        engine.text = text
        hotkey.on_start()
        for thread in threading.enumerate():
            if thread.name == "window-check":
                thread.join(2)
        before = len(injector.typed)
        hotkey.on_finish()
        wait_for(lambda before=before: len(injector.typed) > before)
        yield


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.mark.parametrize("typed_by_hand", [False, True])
def test_a_key_typed_by_the_user_forgets_the_text_before_the_cursor(fakes, typed_by_hand):
    """« …je pense que » without a « point », then the user presses Enter to send the message:
    the next dictation starts a new sentence."""
    service = DictationService(Config(), lambda status: None)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    steps = dictations(service, fakes["hotkey"], fakes["injector"], ["je pense que", "il pleut"])
    next(steps)
    if typed_by_hand:
        fakes["hotkey"].on_other_key()
    next(steps)
    service.pipeline.stop()
    assert fakes["injector"].typed == ["Je pense que ", "Il pleut " if typed_by_hand else "il pleut "]


def test_another_window_forgets_the_text_before_the_cursor(fakes, monkeypatch):
    windows = iter([wayland.Window(w, "", "app", {wayland.ACTIVATED}) for w in ["w1", "w1", "w2"]])
    monkeypatch.setattr(wayland, "front_window", lambda watcher=None: next(windows))
    service = DictationService(Config(), lambda status: None)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    for _ in dictations(
        service, fakes["hotkey"], fakes["injector"], ["je pense que", "il pleut", "et voilà"]
    ):
        pass
    service.pipeline.stop()
    assert fakes["injector"].typed == ["Je pense que ", "il pleut ", "Et voilà "]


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
    fakes["engine"].text = "Ouvre le projet Orapheo."
    run_dictation(service, fakes["command_hotkey"])
    (agent,) = FakeRunner.instances
    assert agent.started and agent.submitted == ["Ouvre le projet Orapheo."]
    assert agent.voice == {
        "heard": "Ouvre le projet Orapheo.",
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
    assert answer.raw == "Ouvre le projet Orapheo."
    assert read_log() == []  # commands are not in the dictation latency log
    assert agent.desktop == "Fenêtre au premier plan : aucune (le bureau)."
    service.stop()
    assert agent.stopped


def test_the_window_in_front_goes_with_a_command(fakes, monkeypatch):
    vault = wayland.Window("k", "Banque.kdbx — KeePassXC", "org.keepassxc.KeePassXC", {wayland.ACTIVATED})
    monkeypatch.setattr(wayland, "front_window", lambda watcher=None: vault)
    service = loaded([])
    service.config.desktop.never_read = ["KeePassXC"]
    run_dictation(service, fakes["command_hotkey"])
    (agent,) = FakeRunner.instances
    assert agent.desktop == "Fenêtre au premier plan : KeePassXC (titre non transmis)."
    service.config.desktop.window_context = False
    service.pipeline.start()
    run_dictation(service, fakes["command_hotkey"])
    assert agent.desktop == ""

    def unavailable(watcher=None):
        raise wayland.WindowsUnavailable("another desktop")

    service.config.desktop.window_context = True
    monkeypatch.setattr(wayland, "front_window", unavailable)
    service.pipeline.start()
    run_dictation(service, fakes["command_hotkey"])
    assert agent.desktop == "" and len(agent.submitted) == 3
    service.stop()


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


def test_scheduled_task_waits_for_the_end_of_a_dictation(fakes, speakers, monkeypatch):
    monkeypatch.setattr(service_module, "ANNOUNCE_RETRY_S", 0.02)
    statuses = []
    service = loaded(statuses)
    (speaker,) = speakers
    fakes["hotkey"].on_start()  # the user dictates
    service.announce_task("Rappel", "Sortir le linge.", "Sortir le linge.")
    notice = statuses[-1]
    assert (notice.stage, notice.raw, notice.message) == (Stage.NOTICE, "Rappel", "Sortir le linge.")
    time.sleep(0.1)
    assert speaker.said == []  # notified at once, not read over the dictation
    fakes["hotkey"].on_finish()
    service.pipeline.stop()
    for _ in range(50):
        if speaker.said:
            break
        time.sleep(0.02)
    assert speaker.said == ["Sortir le linge."]
    service.submit_task_request("résume la page")
    assert FakeRunner.instances[0].submitted[-1] == "résume la page" and speaker.said[-1] == "C'est ouvert."
    assert service.scheduler is None  # the fake runner opens no agent
    service.stop()


def late_answers(monkeypatch, delay=0.05):
    pending = []

    def submit(self, request, done, voice=None, ticket=None, desktop=""):
        pending.append(done)

    monkeypatch.setattr(FakeRunner, "submit", submit)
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
    from orapheo.agent.agent import Action

    asked = []

    def confirm(*args):
        asked.append(args)
        return concurrent.futures.Future()

    service = DictationService(config, lambda s: None, confirm=confirm)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    run_dictation(service, fakes["command_hotkey"])
    action = Action("trash_path", {"path": "~/a.txt"})
    FakeRunner.instances[0].confirm("jette a.txt", action, "tool")
    time.sleep(0.2)
    assert asked == [("jette a.txt", action, "tool")] and speakers[0].fillers == []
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
    from orapheo.tts import pocket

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


# --- hands-free mode ----------------------------------------------------------------------------


class FakeListener:
    instances: ClassVar[list["FakeListener"]] = []

    def __init__(
        self,
        name,
        detect,
        on_event,
        *,
        busy,
        options,
        load,
        judge,
        retract,
        voice,
        confirm,
        dictation,
        trace,
        bare=None,
        bare_commands=(),
        on_bare=None,
        bare_voice=None,
    ):
        self.name, self.detect, self.on_event, self.busy, self.options = name, detect, on_event, busy, options
        self.load, self.judge, self.retract = load, judge, retract
        self.voice, self.confirm, self.dictation, self.trace = voice, confirm, dictation, trace
        self.bare, self.bare_commands, self.on_bare = bare, bare_commands, on_bare
        self.bare_voice = bare_voice
        self.last_capture = None
        self.last_start = self.last_end = self.last_score = None
        self.named = self.dictating = False
        self.started = self.stopped = False
        self.resets = self.follow_ups = self.dismissals = 0
        FakeListener.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def push(self, chunk, rate=16000):
        pass

    def reset(self):
        self.resets += 1

    def follow_up(self):
        self.follow_ups += 1

    def dismiss(self):
        self.dismissals += 1

    def expect_answer(self, on_answer, timeout_s):
        self.on_answer, self.answer_timeout = on_answer, timeout_s

    def cancel_answer(self):
        self.on_answer = None


@pytest.fixture
def hands_free(fakes, monkeypatch):
    import orapheo.wake.listener as listener

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    config = Config()
    config.wake.enabled = True
    statuses = []
    service = loaded(statuses, config)
    (wake,) = FakeListener.instances
    return service, wake, statuses


def test_hands_free_listens_for_the_name(hands_free, fakes):
    service, wake, _ = hands_free
    recorder = service.pipeline.recorder
    assert service.wake_active and wake.started and wake.name == "Jason"
    assert recorder.listener == wake.push and recorder.keep_open
    assert wake.options.recover_s == 1.0 and wake.options.follow_up_s == 6.0
    judge = wake.judge  # the end of a request: 1 s if finished, 2.5 s if doubtful, 5 s if not
    assert (judge.options.finished_s, judge.options.doubt_s, judge.options.unfinished_s) == (1.0, 2.5, 5.0)
    # the dictation's local model looks for the name, with a prompt holding it in a command
    fakes["engine"].text = "Jason, ouvre le dossier."
    assert wake.detect(np.zeros(16000)) == "Jason, ouvre le dossier."
    # the text of a paused request: the name alone as prompt (no example command to complete)
    prompts = []
    fakes["engine"].transcribe = lambda audio, prompt=None, **kw: prompts.append(prompt) or "Ouvre le…"
    judge.intonation = lambda audio: 0.9
    assert judge(np.zeros(16000)) == 2.5 and prompts == ["Jason,"]


def test_commands_without_the_name_off_by_default(hands_free):
    _, wake, _ = hands_free
    assert wake.bare is None and wake.bare_commands == () and wake.on_bare is None


@pytest.mark.parametrize("mode", ["observe", "on"])
def test_commands_without_the_name_press_their_keys(fakes, monkeypatch, mode):
    import orapheo.wake.listener as listener
    from orapheo.desktop import keys

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    pressed = []
    monkeypatch.setattr(keys, "press", pressed.append)
    config = Config()
    config.wake.enabled = True
    config.wake.bare_commands = mode
    loaded([], config)
    (wake,) = FakeListener.instances
    assert wake.bare is not None and [c.keys for c in wake.bare_commands] == ["pageup", "pagedown"]
    if mode == "observe":
        assert wake.on_bare is None
        return
    wake.on_bare(wake.bare_commands[1])
    assert pressed == ["pagedown"]


def test_commands_without_the_name_in_the_users_words(fakes, monkeypatch):
    import orapheo.wake.listener as listener

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    config = Config()
    config.wake.enabled = True
    config.wake.bare_commands = "on"
    config.wake.bare_phrases["pagedown"] = ["descends", "page suivante"]
    loaded([], config)
    (wake,) = FakeListener.instances
    assert [c.phrases for c in wake.bare_commands] == [("plus haut",), ("descends", "page suivante")]
    assert wake.bare_voice is None  # the name is not recorded: its encoder is not loaded


def test_commands_without_the_name_looked_for_quickly_then_wholly():
    """Whisper on a window cut short, then on its whole window if it wrote no command (unless the
    speaker went on meanwhile)."""
    from orapheo.stt.local import FasterWhisperEngine

    service = DictationService(Config(), lambda status: None)
    service.config.wake.bare_commands = "on"
    engine, written, windows = FasterWhisperEngine(), [], []

    def brief(audio, *, window_s=30.0, details=None):
        windows.append(window_s)
        details.update(avg_logprob=-0.21234, no_speech_prob=0.0)
        return written.pop(0)

    engine.transcribe_brief = brief
    bare, audio = service._make_bare(engine), np.zeros(16000, dtype=np.float32)
    written[:] = ["Plus bas. Plus bas."]
    assert bare(audio) == "plus bas" and windows == [15.0]
    assert bare.details == {"words": 4, "avg_logprob": -0.212, "no_speech_prob": 0.0}
    written[:] = ["Cuba.", "Plus bas."]
    assert bare(audio) == "Plus bas." and windows == [15.0, 15.0, 30.0]
    written[:] = ["Cuba."]
    assert bare(audio, lambda: False) == "Cuba." and len(windows) == 4


def test_hands_free_request_goes_to_the_agent(hands_free, fakes, tones, speakers):
    from orapheo.wake.listener import WakeEvent

    service, wake, statuses = hands_free
    wake.on_event(WakeEvent.WAKE, None)
    assert statuses[-1].stage is Stage.LISTENING and statuses[-1].command and statuses[-1].wake
    fakes["engine"].text = "Jason, ouvre le navigateur."
    wake.on_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    service.pipeline.stop()  # drain the worker queue
    (agent,) = FakeRunner.instances
    assert agent.submitted == ["Ouvre le navigateur."]  # the name is not part of the request
    assert agent.voice["hands_free"] is True and agent.voice["heard"] == "Jason, ouvre le navigateur."
    assert tones == []  # off by default: they came too late to help
    assert speakers[0].wakes == 2  # the audio output woken up: name heard, request handed over
    assert wake.follow_ups == 1  # a request may follow without the name
    assert speakers[0].said == ["C'est ouvert."]


def test_dictation_request_starts_a_streaming_dictation(hands_free, fakes, speakers):
    from orapheo.dictation.stream import DictationEnd, StreamingDictation

    service, wake, statuses = hands_free
    fakes["engine"].stream_words = lambda audio, prompt=None: []
    assert wake.dictation("Jason, ouvre le navigateur.") is None  # a request for the agent
    stream = wake.dictation("Jason, dictée.")
    assert isinstance(stream, StreamingDictation)
    assert stream.formatter is service.formatter  # the same text as with the key
    assert statuses[-1].stage is Stage.DICTATING and "c'est fini" in statuses[-1].message
    assert wake.dictation("Prends note.") is not None  # (follow-up: without the name)
    stream.finish(DictationEnd.FINISHED)
    assert statuses[-1].stage is Stage.STANDBY and statuses[-1].message == "Dictée terminée."
    assert speakers[0].said[-1] == "Dictée terminée."


def test_key_request_opens_no_follow_up(hands_free, fakes):
    service, wake, _ = hands_free
    fakes["engine"].text = "Ouvre le projet."
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == ["Ouvre le projet."]
    assert wake.follow_ups == 0
    assert wake.resets == 1  # the key came first: the hands-free capture was abandoned


def test_hands_free_events_reach_the_status(hands_free):
    from orapheo.wake.listener import WakeEvent

    _, wake, statuses = hands_free
    for event in (WakeEvent.CANCEL, WakeEvent.FOLLOW_UP, WakeEvent.STANDBY):
        wake.on_event(event, None)
    assert [s.stage for s in statuses[-3:]] == [Stage.CANCELLED, Stage.FOLLOW_UP, Stage.STANDBY]


def test_stop_and_resume_listening_by_voice(hands_free, fakes, speakers):
    service, wake, statuses = hands_free
    recorder = service.pipeline.recorder
    fakes["engine"].text = "Arrête d'écouter, s'il te plaît."
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == []  # handled here, not by the model
    assert wake.stopped and not service.wake_active
    assert recorder.listener is None and not recorder.keep_open and recorder.closed
    # answered like any request (the interface counts the requests waiting for an answer)
    answer, sleep = statuses[-2:]
    assert answer.stage is Stage.ANSWER and answer.raw == "Arrête d'écouter, s'il te plaît."
    assert "Micro fermé" in answer.message and sleep.stage is Stage.SLEEP
    assert speakers[0].said == ["D'accord, je n'écoute plus."]

    service.pipeline.start()
    fakes["engine"].text = "Reprends l'écoute."
    run_dictation(service, fakes["command_hotkey"])
    assert service.wake_active and len(FakeListener.instances) == 2
    assert recorder.keep_open and recorder.listener == FakeListener.instances[1].push
    answer, standby = statuses[-2:]
    assert answer.stage is Stage.ANSWER and "Jason" in answer.message and standby.stage is Stage.STANDBY


def test_hands_free_needs_the_agent(fakes):
    config = Config()
    config.hotkey.command_key = ""
    service = loaded([], config)
    assert service.agent is None
    assert "pas disponibles" in service.set_wake(True)
    assert not service.wake_active


def test_cloud_dictation_looks_for_the_name_locally(fakes, monkeypatch):
    import orapheo.stt.local as local
    import orapheo.wake.listener as listener

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    made = []

    class LocalEngine(FakeEngine):
        def __init__(self, model, **options):
            super().__init__()
            made.append((model, options))

    monkeypatch.setattr(local, "FasterWhisperEngine", LocalEngine)
    config = Config()
    config.stt.engine = "openai"
    config.wake.enabled = True
    loaded([], config)
    assert made == [("small", {"language": "fr", "device": "auto"})]


def test_failed_hand_over_still_answers(hands_free, fakes, monkeypatch):
    service, _, statuses = hands_free
    monkeypatch.setattr(service, "_hand_over", lambda status: 1 / 0)
    fakes["engine"].text = "Ouvre le projet."
    run_dictation(service, fakes["command_hotkey"])
    assert (
        statuses[-1].stage is Stage.ANSWER and statuses[-1].error and statuses[-1].raw == "Ouvre le projet."
    )


def test_faint_hands_free_request_is_transcribed_anyway(hands_free, fakes):
    service, _, _ = hands_free
    service.pipeline.vad = lambda audio: audio[:100]  # far from the microphone: hardly any speech found
    fakes["engine"].text = "Jason, ferme le gestionnaire de fichiers."
    status = service.pipeline.process_command(np.ones(32000, dtype=np.float32), name="Jason")
    assert status.stage is Stage.REQUEST and status.text == "Ferme le gestionnaire de fichiers."


def test_nothing_understood_after_the_name(hands_free, fakes, speakers):
    service, wake, _ = hands_free
    fakes["engine"].text = "Jason."  # the name alone: no request
    status = service.pipeline.process_command(np.ones(16000, dtype=np.float32), name="Jason")
    assert status.stage is Stage.NO_SPEECH and status.wake
    assert speakers[0].said == ["Je n'ai pas compris. Pouvez-vous répéter ?"]
    assert wake.follow_ups == 1  # repeat without the name
    assert FakeRunner.instances[0].submitted == []


def test_nothing_understood_in_a_follow_up_goes_back_to_standby(hands_free, fakes, speakers):
    from orapheo.agent.ticket import Ticket
    from orapheo.wake.listener import WakeEvent

    service, wake, _ = hands_free
    sent = []
    service.pipeline.submit_command = lambda audio, name, ticket=None: sent.append(ticket)
    wake.last_start = "follow_up"  # a capture started without the name (after an answer)
    service._on_wake_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    wake.last_start = "name"
    service._on_wake_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    assert sent[0] in service._unnamed_requests and sent[1] not in service._unnamed_requests
    fakes["engine"].text = "Jason."  # nothing after the name: nothing understood
    status = service.pipeline.process_command(np.ones(16000, dtype=np.float32), name="Jason", ticket=sent[0])
    assert status.stage is Stage.NO_SPEECH
    assert speakers[0].said == [] and wake.follow_ups == 0  # silent, no new follow-up window
    assert isinstance(sent[0], Ticket)


@pytest.mark.parametrize(
    ("score", "text", "sent"),
    [
        (0.33, "Salut, ça va ? Oh, arrêtez-moi.", False),  # a conversation taken for the name
        (0.33, "Jazon, ouvre le dossier.", True),  # a real call, said from afar
        (0.33, "Tu m'entends, Jason ? Ouvre le dossier.", True),
        (0.20, "Les zones, ouvre le dossier.", True),  # surely the user's voice: Whisper is wrong
        (None, "Ouvre le dossier.", True),  # no alert (transcribed standby, follow-up)
    ],
)
def test_request_without_the_name_after_a_doubtful_alert(hands_free, fakes, speakers, score, text, sent):
    from orapheo.wake.listener import WakeEvent

    service, wake, _ = hands_free
    tickets = []
    service.pipeline.submit_command = lambda audio, name, ticket=None: tickets.append(ticket)
    wake.last_start, wake.last_score = "name", score
    service._on_wake_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    fakes["engine"].text = text
    status = service.pipeline.process_command(
        np.ones(16000, dtype=np.float32), name="Jason", ticket=tickets[0]
    )
    assert len(FakeRunner.instances[0].submitted) == sent
    assert status.stage is (Stage.REQUEST if sent else Stage.NO_SPEECH)
    if not sent:  # silent, no follow-up window, and speech going on does not take it back
        assert speakers[0].said == [] and wake.follow_ups == 0
        assert wake.dismissals == 1 and not tickets[0].retract()


def test_doubtful_request_taken_back_is_not_dropped(hands_free, fakes):
    from orapheo.wake.listener import WakeEvent

    service, wake, _ = hands_free
    tickets = []
    service.pipeline.submit_command = lambda audio, name, ticket=None: tickets.append(ticket)
    wake.last_start, wake.last_score = "name", 0.33
    service._on_wake_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))

    def transcribe(audio, **kw):  # speech resumes meanwhile: the capture goes on
        tickets[0].retract()
        return "Oui, c'est ça."

    fakes["engine"].transcribe = transcribe
    status = service.pipeline.process_command(
        np.ones(16000, dtype=np.float32), name="Jason", ticket=tickets[0]
    )
    assert status.stage is Stage.CANCELLED and wake.dismissals == 0


def test_too_long_hands_free_request(hands_free, speakers):
    from orapheo.wake.listener import WakeEvent

    service, wake, statuses = hands_free
    assert wake.options.max_capture_s == 45.0  # (wake.max_request_s, under the audio limit)
    wake.last_start, wake.last_end = "follow_up", "too_long"  # a conversation after an answer
    service._on_wake_event(WakeEvent.CANCEL, None)
    assert speakers[0].said == [] and statuses[-1].stage is Stage.CANCELLED
    wake.last_start = "name"  # the user called: told why nothing happens
    service._on_wake_event(WakeEvent.CANCEL, None)
    assert speakers[0].said == ["Demande trop longue : je ne l'ai pas envoyée."]
    wake.last_end = "alone"  # the name alone, then nothing: silent as before
    service._on_wake_event(WakeEvent.CANCEL, None)
    assert len(speakers[0].said) == 1


class WordsEngine:
    """Whisper's words for each confirmation prompt (chosen by a word of its command)."""

    def __init__(self, by_command):
        self.by_command, self.prompts = by_command, []

    def transcribe_words(self, audio, *, prompt=None, details=None):
        self.prompts.append(prompt)
        if details is not None:
            details["probabilities"] = [0.001] * 4
        return next(words for key, words in self.by_command.items() if key in prompt)


@pytest.fixture
def confirm_with(hands_free, monkeypatch):
    """The name's confirmation of the service, given Whisper's words per prompt."""
    import orapheo.stt.local as local
    import orapheo.wake.voice as voice

    service, _, _ = hands_free
    monkeypatch.setattr(voice.VoiceModel, "for_name", classmethod(lambda cls, name: object()))
    monkeypatch.setattr(voice, "VoiceMatcher", lambda model, encoder: "matcher")
    monkeypatch.setattr(voice, "Encoder", lambda: None)
    monkeypatch.setattr(local, "FasterWhisperEngine", WordsEngine)

    def make(by_command):
        engine = WordsEngine(by_command)
        _, confirm = service._make_voice(engine)
        return engine, confirm

    return make


def said(*words):
    return [(w, 0.5 + 0.3 * i, 0.8 + 0.3 * i) for i, w in enumerate(words)]


def test_prompt_echo_on_noise_is_refused(confirm_with):
    # On noise, Whisper copies the end of its prompt; with another prompt, another command.
    engine, confirm = confirm_with(
        {
            "Documents": said(" Jason,", " ouvre", " le", " dossier."),
            "heure": said(" Jason,", " quelle", " heure", " est-il ?"),
            "son plus fort": said(" Jason,", " mets", " le", " son."),
        }
    )
    assert confirm(np.zeros(32000), 0.8) is None
    assert confirm.details["echo"] == "refused" and len(engine.prompts) == 2  # stopped at the first


def test_real_request_like_the_prompt_is_kept(confirm_with):
    # « Jason, ouvre le dossier Images », cut a second after the name: like the prompt's
    # command, but real speech stays the same whatever the prompt.
    real = said(" Jason,", " ouvre", " le", " dossier")
    engine, confirm = confirm_with({"Documents": real, "heure": real, "son plus fort": real})
    assert confirm(np.zeros(32000), 0.8) == "ouvre le dossier"
    assert confirm.details["echo"] == "kept" and len(engine.prompts) == 3


def test_other_requests_are_confirmed_at_once(confirm_with):
    engine, confirm = confirm_with({"Documents": said(" Jason,", " ferme", " la", " fenêtre.")})
    assert confirm(np.zeros(32000), 0.8) == "ferme la fenêtre."
    assert "echo" not in confirm.details and len(engine.prompts) == 1
    engine, confirm = confirm_with({"Documents": said(" Jason.")})  # the name alone
    assert confirm(np.zeros(32000), 0.8) == "" and len(engine.prompts) == 1


def test_nothing_said_with_a_key_stays_silent(hands_free, fakes, speakers):
    service, wake, _ = hands_free
    service.pipeline.vad = lambda audio: audio[:0]
    run_dictation(service, fakes["command_hotkey"])
    assert speakers[0].said == [] and wake.follow_ups == 0


def test_hands_free_sounds_when_asked(fakes, monkeypatch, tones):
    import orapheo.wake.listener as listener
    from orapheo.wake.listener import WakeEvent

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    config = Config()
    config.wake.enabled = config.wake.tones = True
    service = loaded([], config)
    (wake,) = FakeListener.instances
    wake.on_event(WakeEvent.WAKE, None)
    wake.on_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    service.pipeline.stop()
    assert tones == ["wake", "end"]


def test_hands_free_request_taken_back_then_completed(hands_free, fakes):
    """« Ouvre le dossier Images. » [speech resumes at once] « Non, Vidéos »: the first request is
    withdrawn before any effect; the interface stops waiting for it."""
    from orapheo.wake.listener import WakeEvent

    service, wake, statuses = hands_free
    FakeRunner.hold = True
    try:
        fakes["engine"].text = "Jason, ouvre le dossier Images."
        wake.on_event(WakeEvent.WAKE, None)
        wake.on_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
        service.pipeline.stop()  # drain the worker queue: handed over, not answered yet
        (agent,) = FakeRunner.instances
        assert agent.submitted == ["Ouvre le dossier Images."] and agent.ticket is not None
        assert wake.retract() is True
        assert agent.ticket.retracted and not agent.ticket.commit()  # the agent will stop there
        retracted = statuses[-1]
        assert retracted.stage is Stage.RETRACTED and retracted.raw == "Ouvre le dossier Images."
        wake.on_event(WakeEvent.RESUMED, None)
        assert statuses[-1].stage is Stage.LISTENING and statuses[-1].wake
        assert wake.retract() is False  # once only
    finally:
        FakeRunner.hold = False


def test_hands_free_request_that_acted_is_not_taken_back(hands_free, fakes):
    from orapheo.wake.listener import WakeEvent

    service, wake, statuses = hands_free
    FakeRunner.hold = True
    try:
        fakes["engine"].text = "Jason, ouvre le dossier Images."
        wake.on_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
        service.pipeline.stop()
        (agent,) = FakeRunner.instances
        assert agent.ticket.commit()  # a tool is being called
        assert wake.retract() is False
        assert all(s.stage is not Stage.RETRACTED for s in statuses)
    finally:
        FakeRunner.hold = False


def test_no_request_to_take_back(hands_free):
    _, wake, _ = hands_free
    assert wake.retract() is False


# --- « laisse tomber » ---------------------------------------------------------------------------


def test_cancel_stops_the_request_under_way(fakes, speakers):
    FakeRunner.hold = True
    try:
        statuses = []
        service = loaded(statuses)
        fakes["engine"].text = "Ouvre le gestionnaire de fichiers."
        run_dictation(service, fakes["command_hotkey"])
        service.pipeline.start()
        fakes["engine"].text = "Laisse tomber."
        run_dictation(service, fakes["command_hotkey"])
        (agent,) = FakeRunner.instances
        assert agent.submitted == ["Ouvre le gestionnaire de fichiers."]  # not sent to the model
        # the cancelled request: its notice closed without a word; the cancel: « D'accord. »
        cancelled = next(s for s in statuses if s.stage is Stage.RETRACTED)
        assert cancelled.raw == "Ouvre le gestionnaire de fichiers."
        answer = statuses[-1]
        assert (
            answer.stage is Stage.ANSWER
            and answer.raw == "Laisse tomber."
            and answer.message == "Demande annulée."
        )
        assert speakers[0].said == ["D'accord."] and speakers[0].stops >= 1  # the reading is cut
    finally:
        FakeRunner.hold = False


def test_cancel_with_nothing_under_way(fakes, speakers):
    statuses = []
    service = loaded(statuses)
    fakes["engine"].text = "Annule."
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == []
    assert statuses[-1].message == "Rien n'était en cours." and speakers[0].said == ["D'accord."]


def test_forget_with_nothing_under_way_forgets_the_conversation(fakes):
    service = loaded([])
    fakes["engine"].text = "Oublie."
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == ["Oublie."]  # the agent clears the conversation


def test_hands_free_request_ending_with_cancel_is_dropped(hands_free, fakes, speakers):
    from orapheo.wake.listener import WakeEvent

    service, wake, statuses = hands_free
    fakes["engine"].text = "Jason, ouvre le navigateur, non, laisse tomber."
    wake.on_event(WakeEvent.REQUEST, np.ones(16000, dtype=np.float32))
    service.pipeline.stop()
    assert FakeRunner.instances[0].submitted == []
    assert statuses[-1].message == "Demande annulée." and speakers[0].said == ["D'accord."]
    assert wake.follow_ups == 0


# --- spoken confirmation ------------------------------------------------------------------------


@pytest.fixture
def asking(fakes, monkeypatch):
    """Hands-free service whose window (a future) is asked to confirm moving a file to the bin."""
    import orapheo.wake.listener as listener
    from orapheo.agent.agent import Action

    FakeListener.instances = []
    monkeypatch.setattr(listener, "WakeListener", FakeListener)
    config = Config()
    config.wake.enabled = True
    statuses, windows = [], []

    def window(request, action, tool):
        windows.append(concurrent.futures.Future())
        return windows[-1]

    service = DictationService(config, statuses.append, confirm=window)
    service.load()
    service.pipeline.vad = lambda a: a
    service.start()
    (wake,) = FakeListener.instances

    def ask(**options):
        action = Action("trash_path", {"path": "~/a.txt"}, **options)
        return service._confirming("jette a.txt", action, "tool")

    yield service, wake, ask, statuses
    service.stop()


def test_confirmation_asked_aloud_and_answered_by_voice(asking, fakes, speakers):
    _, wake, ask, statuses = asking
    future = ask()
    question = "Mettre à la corbeille « a.txt » demande une autorisation. Je peux continuer ?"
    assert speakers[0].said == [question]
    assert wake.answer_timeout == 15.0
    fakes["engine"].text = "Oui, vas-y."
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert future.result(timeout=1) == "yes"
    assert statuses[-1].stage is Stage.STANDBY  # the icon leaves « listening »
    assert wake.on_answer is None and speakers[0].stops == 0  # done: listening stopped


@pytest.mark.parametrize(("heard", "answer"), [("Non.", "no"), ("Oui… attends, non.", "no")])
def test_spoken_refusals(asking, fakes, heard, answer):
    _, wake, ask, _ = asking
    future = ask()
    fakes["engine"].text = heard
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert future.result(timeout=1) == answer


def test_answer_not_understood_is_asked_again_then_refused(asking, fakes, speakers):
    _, wake, ask, _ = asking
    future = ask()
    fakes["engine"].text = "La vie !"
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert not future.done() and speakers[0].said[-1] == "Je n'ai pas compris : oui ou non ?"
    wake.on_answer(np.ones(8000, dtype=np.float32))  # asked again: listening again
    assert future.result(timeout=1) == "no"
    assert speakers[0].said[-1] == "Je n'ai pas compris : je ne le fais pas."


def test_nothing_heard_leaves_the_window_open(asking, speakers):
    _, wake, ask, _ = asking
    future = ask()
    wake.on_answer(None)
    assert not future.done()
    assert speakers[0].said[-1].startswith("Je n'ai rien entendu")


def test_click_stops_the_question(asking, speakers):
    _, wake, ask, _ = asking
    future = ask()
    future.set_result("session")  # « Autoriser pour la session »: a click only
    assert wake.on_answer is None and speakers[0].stops == 1


def test_command_key_answers_the_question(asking, fakes):
    service, _, ask, statuses = asking
    future = ask()
    fakes["engine"].text = "D'accord."
    run_dictation(service, fakes["command_hotkey"])
    assert future.result(timeout=1) == "yes"
    assert FakeRunner.instances[0].submitted == []  # an answer, not a request
    assert statuses[-1].stage is Stage.RETRACTED  # its « je réfléchis » notice closed


def test_unsure_spoken_yes_is_asked_again(asking, fakes, speakers):
    """A short noise passing Silero: Whisper writes the prompt's « D'accord. », unsure of it."""
    _, wake, ask, _ = asking
    future = ask()
    fakes["engine"].transcribe_scored = lambda audio, prompt=None: ("D'accord.", -0.82)
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert not future.done() and speakers[0].said[-1] == "Je n'ai pas compris : oui ou non ?"
    fakes["engine"].transcribe_scored = lambda audio, prompt=None: ("Non, laisse tomber.", -0.78)
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert future.result(timeout=1) == "no"  # a no needs no such care


def test_a_spoken_yes_does_not_pay(asking, fakes, speakers):
    """Another person or a video may say yes: only a click allows it; a no still refuses."""
    service, wake, ask, _ = asking
    future = ask(by_click=True)
    assert "cliquez sur Autoriser" in speakers[0].said[0]
    fakes["engine"].text = "Oui, vas-y."
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert not future.done() and "ne suffit pas" in speakers[0].said[-1]
    wake.on_answer(np.ones(8000, dtype=np.float32))  # insisted: the window stays open, in silence
    assert not future.done() and len(speakers[0].said) == 2
    fakes["engine"].text = "Non."  # the command key still answers
    run_dictation(service, fakes["command_hotkey"])
    assert future.result(timeout=1) == "no"


def test_a_yes_with_the_command_key_does_not_pay_either(asking, fakes, speakers):
    service, _, ask, _ = asking
    future = ask(by_click=True)
    fakes["engine"].text = "Oui."
    run_dictation(service, fakes["command_hotkey"])
    assert not future.done() and "ne suffit pas" in speakers[0].said[-1]
    future.set_result("yes")  # the click


# --- streaming dictation from the keyboard --------------------------------------------------------


class FakeFeeder:
    instances: ClassVar[list["FakeFeeder"]] = []

    def __init__(self, dictation, *, vad=None, busy=lambda: False):
        self.dictation, self.busy = dictation, busy
        self.started, self.stops = False, []
        FakeFeeder.instances.append(self)

    def start(self):
        self.started = True

    def push(self, chunk, rate=16000):
        pass

    def stop(self, reason=None):
        from orapheo.dictation.stream import DictationEnd

        self.stops.append(reason or DictationEnd.STOPPED)

    def join(self, timeout=None):
        """What its thread does once stopped: the dictation ends."""
        if self.stops:
            self.dictation.finish(self.stops[-1])


@pytest.fixture
def feeders(fakes, monkeypatch):
    import orapheo.dictation.stream as stream

    FakeFeeder.instances = []
    monkeypatch.setattr(stream, "StreamFeeder", FakeFeeder)
    fakes["engine"].stream_words = lambda audio, prompt=None: []
    return FakeFeeder.instances


def double_tap(hotkey):
    hotkey.on_start()
    hotkey.on_cancel()
    hotkey.on_start()
    hotkey.on_double_tap()


def test_double_tap_starts_a_streaming_dictation_a_tap_ends_it(fakes, feeders, tones, speakers, monkeypatch):
    from orapheo.dictation.stream import DictationEnd

    statuses, config = [], Config()
    config.audio.keep_open = False  # the microphone opens with the keys only
    service = loaded(statuses, config)
    recorder, hotkey = service.pipeline.recorder, fakes["hotkey"]
    assert not recorder.keep_open
    double_tap(hotkey)
    (feeder,) = feeders
    assert feeder.started and recorder.listener == feeder.push
    assert recorder.keep_open and recorder.opened == 1 and not recorder.recording
    assert feeder.dictation.formatter is service.formatter
    assert statuses[-1].stage is Stage.DICTATING and "Ctrl droite" in statuses[-1].message
    assert tones == ["wake"]
    # a tap: the sentence in progress typed, the dictation over, the microphone closed
    hotkey.on_start()
    assert feeder.stops == [DictationEnd.KEY]
    hotkey.on_cancel()
    feeder.join()
    assert recorder.listener is None and not recorder.keep_open and recorder.closed
    assert statuses[-1].stage is Stage.STANDBY and statuses[-1].message == "Dictée terminée (touche)."
    assert tones == ["wake", "end"]
    assert speakers == [] or speakers[0].said == []  # nothing said: the user stopped it
    # the stopping tap and another one right after: no new dictation
    hotkey.on_start()
    hotkey.on_double_tap()
    assert len(feeders) == 1
    monkeypatch.setattr(service_module, "RESTART_AFTER_STOP_S", 0)
    double_tap(hotkey)
    assert len(feeders) == 2
    service.stop()  # quitting ends it, the sentence in progress typed
    assert feeders[1].stops == [DictationEnd.STOPPED]


def test_keyboard_dictation_hands_the_microphone_back_to_the_standby(hands_free, fakes, feeders, tones):
    from orapheo.dictation.stream import DictationEnd

    service, wake, statuses = hands_free
    recorder = service.pipeline.recorder
    double_tap(fakes["hotkey"])
    (feeder,) = feeders
    assert recorder.listener == feeder.push  # the standby hears nothing meanwhile
    assert wake.dictation("Jason, dictée.") is None  # one dictation at a time
    feeder.dictation.finish(DictationEnd.FINISHED)  # « Jason, c'est fini »
    assert recorder.listener == wake.push and recorder.keep_open
    assert statuses[-1].stage is Stage.STANDBY and not statuses[-1].wake
    assert wake.follow_ups == 0


def test_command_key_ends_a_keyboard_dictation_once_held(fakes, feeders, monkeypatch):
    from orapheo.dictation.stream import DictationEnd

    service = loaded([])
    double_tap(fakes["hotkey"])
    (feeder,) = feeders
    monkeypatch.setattr(service_module, "COMMAND_START_DELAY_S", 0.05)
    command = fakes["command_hotkey"]
    command.on_start()  # Right Shift for a capital, typed by hand: the dictation goes on
    command.on_cancel()
    assert feeder.stops == []
    command.on_start()
    time.sleep(0.15)
    assert feeder.stops == [DictationEnd.KEY]
    feeder.join()
    command.on_finish()
    service.stop()


def test_the_name_looked_for_by_a_small_model_unless_the_gpu_computes_float16(fakes, monkeypatch):
    import orapheo.stt.local as local

    service = DictationService(Config(), lambda status: None)
    service.engine = fakes["engine"]
    assert service._name_engine() is fakes["engine"]  # float16 GPU: the dictation's model
    service = DictationService(Config(), lambda status: None)
    service.engine = fakes["engine"]
    monkeypatch.setattr(local, "computes_float16", lambda: False)  # GTX 10xx, or no GPU
    engine = service._name_engine()
    assert isinstance(engine, local.FasterWhisperEngine) and engine.model_name == "small"
    assert engine._model is None and service._name_engine() is engine  # loaded once, later
    config = Config()
    config.wake.model = config.stt.model  # chosen: kept
    service = DictationService(config, lambda status: None)
    service.engine = fakes["engine"]
    assert service._name_engine() is fakes["engine"]
    config = Config()
    config.stt.model = "small"  # the dictation's model is already a small one
    service = DictationService(config, lambda status: None)
    service.engine = fakes["engine"]
    assert service._name_engine() is fakes["engine"]


def test_keyboard_dictation_needs_a_local_whisper(fakes, monkeypatch):
    import orapheo.dictation.stream as stream

    monkeypatch.setattr(stream, "StreamFeeder", FakeFeeder)
    statuses = []
    service = loaded(statuses)
    monkeypatch.setattr(service, "_name_engine", lambda: fakes["engine"])  # (no stream_words)
    double_tap(fakes["hotkey"])
    assert statuses[-1].stage is Stage.ERROR and "Whisper" in statuses[-1].error
    service.stop()


def test_a_sample_is_transcribed_without_typing(fakes):
    """The microphone test of the settings: what Whisper hears, nothing typed nor remembered."""
    service = DictationService(Config(), lambda status: None)
    with pytest.raises(RuntimeError):
        service.transcribe_sample(np.ones(16000, dtype=np.float32))
    service.load()
    service.pipeline.vad = lambda a: a
    fakes["engine"].text = " bonjour point "
    assert service.transcribe_sample(np.ones(16000, dtype=np.float32)) == "bonjour point"
    assert service.transcribe_sample(np.ones(1600, dtype=np.float32)) == ""  # 0.1 s: no speech
    assert fakes["injector"].typed == []


@pytest.mark.parametrize(
    ("said", "message", "spoken", "opens"),
    [
        (
            "Comment je fais pour effacer un mot ?",
            "Jason, efface le dernier mot : efface le dernier mot tapé",
            "Dites : Jason, efface le dernier mot.",
            False,
        ),
        ("Qu'est-ce que je peux te dire ?", "Aide-mémoire ouvert.", "Voici l'aide-mémoire.", True),
    ],
)
def test_help_is_answered_without_the_model(fakes, speakers, said, message, spoken, opens):
    statuses = []
    service = loaded(statuses)
    opened = []
    service.on_open_help = lambda: opened.append(True)
    fakes["engine"].text = said
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == []  # handled here, not by the model
    answer = statuses[-1]
    assert (answer.stage, answer.raw, answer.message) == (Stage.ANSWER, said, message)
    assert speakers[0].said == [spoken] and opened == ([True] if opens else [])
    service.stop()


def test_other_questions_go_to_the_model(fakes):
    service = loaded([])
    fakes["engine"].text = "Comment faire pour monter le son ?"  # not one of its commands
    run_dictation(service, fakes["command_hotkey"])
    assert FakeRunner.instances[0].submitted == ["Comment faire pour monter le son ?"]
    service.stop()


def test_help_during_a_dictation_is_said_not_opened(fakes, speakers):
    statuses = []
    service = loaded(statuses)
    opened = []
    service.on_open_help = lambda: opened.append(True)
    service._help_in_dictation(service.help_catalog().request("Jason, aide", dictation=True))
    notice = statuses[-1]
    assert notice.stage is Stage.NOTICE and notice.raw == "Aide-mémoire" and opened == []
    assert speakers[0].said[-1].startswith("Pour finir : Jason, fin de dictée.")
    service.stop()


def test_dictation_asked_by_the_agent(hands_free, fakes, feeders, speakers):
    """« …le paragraphe que je vais te dicter »: typed as said, the text given back to the model."""
    import threading
    import time

    from orapheo.dictation.stream import DictationEnd, Piece

    service, wake, statuses = hands_free
    recorder = service.pipeline.recorder
    out = {}
    worker = threading.Thread(
        target=lambda: out.setdefault("r", service.dictate_for_agent(start_timeout_s=5))
    )
    worker.start()
    while not feeders:
        time.sleep(0.01)
    (feeder,) = feeders
    assert recorder.listener == feeder.push  # the microphone goes to the dictation
    assert speakers[0].said == ["Je t'écoute. Dis « Jason, c'est fini » quand tu as terminé."]
    dictation = feeder.dictation
    first = "Pour conclure, une réussite."
    dictation.on_typed(Piece(first, "pour conclure virgule une réussite point", typed=first + " "))
    dictation.on_typed(Piece("Bonne lecture.", "bonne lecture point", typed="Bonne lecture. "))
    # « virgule » after it: the point and the space left for the next words taken back
    dictation.on_typed(Piece(", fin.", "virgule fin point", backspaces=2, typed=", fin. "))
    dictation.finish(DictationEnd.FINISHED)  # « Jason, c'est fini »
    worker.join(5)
    # the space typed between two sentences kept (« musée.Bonne lecture. » given to the model, live)
    assert out["r"] == ("Pour conclure, une réussite. Bonne lecture, fin.", "finished")
    assert recorder.listener == wake.push  # back to the hands-free listening
    stages = [s.stage for s in statuses]
    assert Stage.DICTATING in stages and statuses[-1].stage is Stage.PROCESSING
    assert "c'est fini" in next(s.message for s in statuses if s.stage is Stage.DICTATING and s.message)


def test_dictation_asked_by_the_agent_given_up_when_nobody_speaks(fakes, feeders, speakers):
    from orapheo.dictation.stream import DictationEnd

    service = loaded([])
    assert service.dictate_for_agent(start_timeout_s=0.05) == ("", "silent")
    assert feeders[0].stops == [DictationEnd.IDLE]
    assert service.dictate_for_agent(start_timeout_s=0.05)[1] == "silent"  # the microphone free again
    # what the user must hear first (the summary of the mail answered), then the usual words
    service.dictate_for_agent(start_timeout_s=0.05, before="Gérard demande l'heure du car.")
    assert speakers[-1].said[-1] == (
        "Gérard demande l'heure du car. Je t'écoute. Dis « Jason, c'est fini » quand tu as terminé."
    )


def test_each_spoken_answer_noted_in_the_journal(asking, fakes):
    """A « oui » taken for a no (18 December 2026) left no trace of what was heard."""
    from orapheo.agent.agent import Action, AgentResult
    from orapheo.agent.journal import to_record

    service, wake, _, _ = asking
    action = Action("trash_path", {"path": "~/a.txt"})
    future = service._confirming("jette a.txt", action, "tool")
    wake.on_answer(None)
    fakes["engine"].text = "La vie !"
    wake.on_answer(np.ones(8000, dtype=np.float32))
    wake.on_answer(np.ones(8000, dtype=np.float32))
    assert future.result(timeout=1) == "no"
    assert action.heard[0] == "rien entendu" and action.heard[1].startswith("« La vie ! » (")
    assert len(action.heard) == 3
    record = to_record(AgentResult("jette a.txt", actions=[action, Action("read_file", {})]))
    assert record["actions"][0]["heard"] == action.heard and "heard" not in record["actions"][1]
