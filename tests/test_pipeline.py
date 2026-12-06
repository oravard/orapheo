import numpy as np
import pytest

from aivoicecontrol.audio.capture import CaptureError
from aivoicecontrol.dictation.pipeline import DictationPipeline, Stage
from aivoicecontrol.dictation.postprocess import DictationFormatter, Edit, PlainFormatter
from aivoicecontrol.platform.base import PlatformError, TextInjector
from aivoicecontrol.stt.base import SttEngine, SttError

ONE_SECOND = np.ones(16000, dtype=np.float32) * 0.1


class FakeEngine(SttEngine):
    def __init__(self, text="bonjour", error=None):
        self.text, self.error, self.calls = text, error, []

    def transcribe(self, audio, *, prompt=None):
        self.calls.append((audio.size, prompt))
        if self.error:
            raise self.error
        return self.text


class FakeInjector(TextInjector):
    def __init__(self, error=None):
        self.typed, self.error = [], error

    def type_text(self, text):
        if self.error:
            raise self.error
        self.typed.append(text)

    def delete_backward(self, count):
        self.typed.append(f"<{count}")


class FakeRecorder:
    def __init__(self, audio=ONE_SECOND, error=None):
        self.audio, self.error = audio, error
        self.recording = False
        self.cancelled = 0

    def start(self):
        if self.error:
            raise self.error
        self.recording = True

    def stop(self):
        self.recording = False
        return self.audio

    def cancel(self):
        self.recording = False
        self.cancelled += 1

    def open(self):
        self.opened = getattr(self, "opened", 0) + 1

    def close(self):
        self.recording = False
        self.closed = getattr(self, "closed", 0) + 1


def make(engine=None, injector=None, recorder=None, vad=lambda a: a, **kw):
    statuses = []
    p = DictationPipeline(
        engine or FakeEngine(),
        injector or FakeInjector(),
        recorder or FakeRecorder(),
        vad=vad,
        on_status=statuses.append,
        **kw,
    )
    return p, statuses


def test_process_types_text_with_trailing_space():
    inj = FakeInjector()
    eng = FakeEngine("bonjour virgule")
    p, statuses = make(engine=eng, injector=inj, formatter=PlainFormatter("style"))
    status = p.process(ONE_SECOND)
    assert status.stage is Stage.TYPED
    assert status.text == status.raw == "bonjour virgule"
    assert inj.typed == ["bonjour virgule "]
    assert eng.calls == [(16000, "style")]
    assert [s.stage for s in statuses] == [Stage.PROCESSING, Stage.TYPED]
    assert 0 <= status.vad_s + status.stt_s + status.type_s <= status.latency_s


def test_formatter_output_is_typed_after_erasing():
    inj = FakeInjector()
    formatter = DictationFormatter()
    formatter.format("je pars demain matin point")
    p, _ = make(engine=FakeEngine("efface le dernier mot soir point"), injector=inj, formatter=formatter)
    status = p.process(ONE_SECOND)
    assert inj.typed == ["<7", "soir. "]
    assert (status.stage, status.text, status.deleted) == (Stage.TYPED, "soir.", 7)
    assert "virgule" in p.engine.calls[0][1]  # the formatter provides the prompt


def test_voice_command_is_reported():
    inj = FakeInjector()
    p, _ = make(engine=FakeEngine("ponctuation automatique"), injector=inj, formatter=DictationFormatter())
    status = p.process(ONE_SECOND)
    assert (status.stage, status.text) == (Stage.COMMAND, "ponctuation automatique")
    assert inj.typed == []


def test_typing_failure_resets_the_formatter_context():
    class Recording(PlainFormatter):
        resets = 0

        def reset(self):
            self.resets += 1

    formatter = Recording()
    p, _ = make(injector=FakeInjector(error=PlatformError("boom")), formatter=formatter)
    assert p.process(ONE_SECOND).stage is Stage.ERROR
    assert formatter.resets == 1


def test_filtered_transcription_types_nothing():
    inj = FakeInjector()
    p, _ = make(engine=FakeEngine("Merci."), injector=inj, formatter=DictationFormatter())
    status = p.process(ONE_SECOND)
    assert (status.stage, status.raw) == (Stage.NO_SPEECH, "Merci.")
    assert inj.typed == []
    assert isinstance(DictationFormatter().format(""), Edit)


def test_silence_skips_engine_and_typing():
    eng, inj = FakeEngine(), FakeInjector()
    p, _ = make(engine=eng, injector=inj, vad=lambda a: a[:0])
    assert p.process(ONE_SECOND).stage is Stage.NO_SPEECH
    assert eng.calls == [] and inj.typed == []


def test_too_little_speech_is_ignored():
    eng = FakeEngine()
    p, _ = make(engine=eng, vad=lambda a: a[:1600])  # 0.1 s
    assert p.process(ONE_SECOND).stage is Stage.NO_SPEECH
    assert eng.calls == []


def test_empty_transcription_types_nothing():
    inj = FakeInjector()
    p, _ = make(engine=FakeEngine(""), injector=inj)
    assert p.process(ONE_SECOND).stage is Stage.NO_SPEECH
    assert inj.typed == []


@pytest.mark.parametrize(
    "engine,injector",
    [
        (FakeEngine(error=SttError("quota")), FakeInjector()),
        (FakeEngine(), FakeInjector(error=PlatformError("wtype missing"))),
    ],
)
def test_errors_are_reported_not_raised(engine, injector):
    p, _ = make(engine=engine, injector=injector)
    status = p.process(ONE_SECOND)
    assert status.stage is Stage.ERROR
    assert status.error in ("quota", "wtype missing")


def test_hotkey_flow_through_worker():
    inj = FakeInjector()
    rec = FakeRecorder()
    p, statuses = make(injector=inj, recorder=rec)
    p.start()
    p.on_start()
    assert rec.recording
    p.on_finish()
    p.stop()  # drains the queue
    assert inj.typed == ["bonjour "]
    assert statuses[0].stage is Stage.LISTENING
    assert statuses[-1].stage is Stage.TYPED


def test_cancel_discards_capture():
    inj, rec = FakeInjector(), FakeRecorder()
    p, statuses = make(injector=inj, recorder=rec)
    p.on_start()
    p.on_cancel()
    assert rec.cancelled == 1 and not rec.recording
    assert inj.typed == []
    assert statuses[-1].stage is Stage.CANCELLED


def test_microphone_error_is_reported():
    p, statuses = make(recorder=FakeRecorder(error=CaptureError("no mic")))
    p.on_start()
    assert statuses[-1].stage is Stage.ERROR
    assert "no mic" in statuses[-1].error


def test_leading_mode_command_transcribes_again_with_the_new_prompt():
    class SwitchingEngine(FakeEngine):
        def transcribe(self, audio, *, prompt=None):
            self.calls.append((audio.size, prompt))
            return "ponctuation automatique oui" if len(self.calls) == 1 else "Ponctuation automatique. Oui."

    eng, inj = SwitchingEngine(), FakeInjector()
    p, _ = make(engine=eng, injector=inj, formatter=DictationFormatter())
    status = p.process(ONE_SECOND)
    assert [prompt for _, prompt in eng.calls][1] is None  # "auto" prompt without vocabulary
    assert "virgule" in eng.calls[0][1]
    assert inj.typed == ["Oui. "]
    assert (status.stage, status.message) == (Stage.TYPED, "ponctuation automatique")


# --- voice commands ----------------------------------------------------------------------


def test_command_is_transcribed_without_dictation_formatting():
    engine = FakeEngine(" Ouvre le projet AIVoiceControl. ")
    formatter = DictationFormatter("fr", "dictee", ["AIVoiceControl"])
    requests = []
    p, statuses = make(engine, formatter=formatter, on_command=requests.append)
    p.on_start(command=True)
    assert statuses[-1].stage is Stage.LISTENING and statuses[-1].command
    p.process(p.recorder.stop(), command=True)
    assert [r.text for r in requests] == ["Ouvre le projet AIVoiceControl."]
    assert requests[0].raw == " Ouvre le projet AIVoiceControl. "
    prompt = engine.calls[0][1]  # command example and vocabulary, no dictation style
    assert prompt == "Ouvre le dossier workspace slash projets slash factures. AIVoiceControl."
    assert p.injector.typed == []
    assert [s.stage for s in statuses] == [Stage.LISTENING, Stage.PROCESSING, Stage.REQUEST]
    assert all(s.command for s in statuses)
    assert statuses[-1].text == "Ouvre le projet AIVoiceControl."


@pytest.mark.parametrize("text", ["Merci.", "  ", "Sous-titres réalisés par la communauté d'Amara.org"])
def test_hallucinated_command_is_not_handed_over(text):
    requests = []
    p, _statuses = make(FakeEngine(text), formatter=DictationFormatter(), on_command=requests.append)
    status = p.process(ONE_SECOND, command=True)
    assert status.stage is Stage.NO_SPEECH and status.command and requests == []


def test_command_transcription_error():
    requests = []
    p, _statuses = make(FakeEngine(error=SttError("API down")), on_command=requests.append)
    status = p.process(ONE_SECOND, command=True)
    assert status.stage is Stage.ERROR and status.command and "API down" in status.error
    assert requests == []


def test_capture_kind_follows_the_key_through_the_queue():
    requests = []
    p, _statuses = make(FakeEngine("cherche la météo"), on_command=requests.append)
    p.start()
    p.on_start(command=True)
    p.on_finish()
    p.on_start()  # a dictation right after
    p.on_finish()
    p.stop()
    assert [r.text for r in requests] == ["cherche la météo"]
    assert p.injector.typed == ["cherche la météo "]


def test_hands_free_request_taken_back_is_not_handed_over():
    from aivoicecontrol.agent.ticket import Ticket

    requests = []
    p, statuses = make(FakeEngine("Jason, ouvre le dossier Images."), on_command=requests.append)
    ticket = Ticket()
    ticket.retract()  # the user went on speaking before the transcription
    status = p.process_command(np.ones(16000, dtype=np.float32), name="Jason", ticket=ticket)
    assert status.stage is Stage.CANCELLED and requests == [] and statuses == []  # nothing shown
    ticket = Ticket()
    p.process_command(np.ones(16000, dtype=np.float32), name="Jason", ticket=ticket)
    assert [r.text for r in requests] == ["Ouvre le dossier Images."] and requests[0].ticket is ticket
