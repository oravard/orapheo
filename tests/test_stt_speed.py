"""The transcription tab: the graphics card really used or not, and the speed measured."""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from orapheo.audio import read_wav
from orapheo.config import Config
from orapheo.dictation.service import DictationService
from orapheo.stt import SttError, speed
from orapheo.stt.local import FasterWhisperEngine, Gpu

CARD = "NVIDIA GeForce RTX 2050"
USABLE = speed.Facts(Gpu(True), CARD, frozenset({"large-v3-turbo", "small"}))
NO_CARD = speed.Facts(Gpu(False), None, frozenset({"large-v3-turbo"}))
NO_LIBS = speed.Facts(Gpu(True, ("libcublas.so.12",)), CARD, frozenset({"large-v3-turbo"}))


class FakeModel:
    """A WhisperModel; ``model`` is CTranslate2's, whose weights come and go."""

    def __init__(self, events, name="m", fails=None):
        self.events, self.name, self.fails = events, name, fails
        self.on_card = True
        self.model = self

    def transcribe(self, audio, **options):
        assert self.on_card
        if self.fails:
            raise self.fails
        self.events.append(f"{self.name} {options['language']}")
        return iter([SimpleNamespace(text=" bonjour ", words=[], avg_logprob=-0.2)]), None

    def unload_model(self, to_cpu=False):
        self.on_card = False
        self.events.append(f"{self.name} {'aside' if to_cpu else 'freed'}")

    def load_model(self):
        self.on_card = True
        self.events.append(f"{self.name} back")


def loaded(model: FakeModel, name="large-v3-turbo", on_gpu=True) -> FasterWhisperEngine:
    engine = FasterWhisperEngine(name)
    engine._model, engine.on_gpu = model, on_gpu
    return engine


@pytest.fixture
def computer(monkeypatch):
    """A usable card; the models loaded are fakes. Returns what happens, in order."""
    events: list[str] = []
    found = SimpleNamespace(events=events, gpu=Gpu(True), fails=None, downloaded=True)

    def load(engine):
        events.append(f"load {engine.model_name} {engine._resolve_device()[0]}")
        engine._model = FakeModel(events, engine.model_name, found.fails)
        engine.on_gpu = engine._resolve_device()[0] == "cuda"

    monkeypatch.setattr("orapheo.stt.local.find_gpu", lambda: found.gpu)
    monkeypatch.setattr(FasterWhisperEngine, "_load", load)
    monkeypatch.setattr(speed, "is_downloaded", lambda model: found.downloaded)
    monkeypatch.setattr(speed, "read_gpu_state", lambda: None)
    return found


def test_the_sample_is_a_sentence_of_five_seconds():
    assert 4.5 < read_wav(speed.SAMPLE).size / 16000 < 5.5


def test_the_running_model_is_measured_as_it_is(computer):
    running = loaded(FakeModel(computer.events, "running"))
    result = speed.measure("large-v3-turbo", "auto", running=running)
    assert result.on_gpu and result.seconds < 1
    assert computer.events == ["running fr"] * 2


def test_the_running_model_leaves_the_card_to_another(computer):
    running = loaded(FakeModel(computer.events, "running"))
    assert speed.measure("small", "cuda", running=running).on_gpu
    assert computer.events == [
        "running aside", "load small cuda", "small fr", "small fr", "small freed", "running back",
    ]  # fmt: skip
    assert running.loaded and running.on_gpu


def test_the_running_model_stays_during_a_measurement_on_the_processor(computer):
    running = loaded(FakeModel(computer.events, "running"))
    assert not speed.measure("large-v3-turbo", "cpu", running=running).on_gpu
    assert not [e for e in computer.events if e.startswith("running")]


def test_a_model_too_big_for_the_card(computer):
    computer.fails = RuntimeError("CUDA failed with error out of memory")
    running = loaded(FakeModel(computer.events, "running"))
    with pytest.raises(speed.TooBig):
        speed.measure("large-v3", "cuda", running=running)
    assert computer.events[-3:] == ["running back", "running aside", "running back"]  # its rest freed


def test_a_model_is_downloaded_first(computer, monkeypatch):
    computer.downloaded = False
    monkeypatch.setattr("faster_whisper.utils.download_model", lambda m: computer.events.append(f"get {m}"))
    speed.measure("small", "cpu", on_download=lambda: computer.events.append("said"))
    assert computer.events[:3] == ["said", "get small", "load small cpu"]


def test_a_card_held_back_is_said_after_a_slow_measurement(computer, monkeypatch):
    monkeypatch.setattr(speed, "SLOW_S", 0.0)
    monkeypatch.setattr(speed, "read_gpu_state", lambda: SimpleNamespace(held_back=True))
    assert speed.measure("small", "cuda").held_back
    assert not speed.measure("small", "cpu").held_back


def test_a_dictation_waits_for_the_model_set_aside():
    engine = loaded(FakeModel([]))
    said = []
    dictation = threading.Thread(target=lambda: said.append(engine.transcribe(np.ones(16000, np.float32))))
    with engine.set_aside():
        dictation.start()
        time.sleep(0.05)
        assert said == []
    dictation.join(5)
    assert said == ["bonjour"]


def test_a_model_that_cannot_come_back_is_loaded_again(computer):
    model = FakeModel(computer.events, "running")
    engine = loaded(model)
    model.load_model = lambda: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
    with engine.set_aside():
        pass
    assert not engine.loaded
    assert engine.transcribe(np.ones(16000, np.float32)) == "bonjour"
    assert "load large-v3-turbo cuda" in computer.events


def test_the_rest_of_a_model_too_big_is_freed_by_the_next_one(monkeypatch):
    events = []

    def whisper_model(name, **options):
        if name == "large-v3":
            raise RuntimeError("CUDA failed with error out of memory")
        return FakeModel(events, name)

    monkeypatch.setattr("faster_whisper.WhisperModel", whisper_model)
    monkeypatch.setattr("orapheo.stt.local.find_gpu", lambda: Gpu(True))
    monkeypatch.setattr("orapheo.stt.local._gpu_compute_type", lambda: "float16")
    monkeypatch.setattr("orapheo.stt.local._leftovers", False)
    with pytest.raises(SttError, match="out of memory"):
        FasterWhisperEngine("large-v3").load()
    FasterWhisperEngine("small").load()
    assert events == ["small aside", "small back"]
    FasterWhisperEngine("base").load()  # nothing left: no detour
    assert len(events) == 2


def test_a_closed_model_leaves_the_card_for_good():
    model = FakeModel([])
    engine = loaded(model)
    engine.close()
    assert model.events == ["m freed"] and not engine.loaded
    with pytest.raises(SttError):  # never loaded again behind the next service's back
        engine.transcribe(np.ones(16000, np.float32))


def test_a_model_closed_during_a_transcription_leaves_the_card_after_it(monkeypatch):
    monkeypatch.setattr("orapheo.stt.local.CLOSE_WAIT_S", 0.01)
    model = FakeModel([])
    engine = loaded(model)

    def transcribe(audio, **options):
        engine.close()
        assert model.on_card
        return iter([]), None

    model.transcribe = transcribe
    engine.transcribe(np.ones(16000, np.float32))
    assert model.events == ["m freed"] and not engine.loaded


def test_a_model_closed_while_set_aside_does_not_come_back():
    model = FakeModel([])
    engine = loaded(model)
    with engine.set_aside():
        engine.close()
    assert model.events == ["m aside", "m freed"] and not engine.loaded


@pytest.mark.parametrize("keep", [False, True])
def test_a_stopped_service_frees_its_models(keep):
    service = DictationService(Config(), lambda status: None)
    dictation, name = FakeModel([]), FakeModel([])
    service.engine, service._standby_engine = loaded(dictation), loaded(name, "small")
    service.stop(keep_engine=keep)
    assert dictation.on_card is keep and not name.on_card


# --- the settings window -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    from PySide6 import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(qapp, monkeypatch):
    """Opens the settings on the transcription tab, on a computer known by its ``facts``."""
    from orapheo.ui.settings import SettingsDialog

    windows = []

    def until(condition):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end
            qapp.processEvents()
            time.sleep(0.005)

    def show(facts, measured=None, *, device="auto", running=None):
        config = Config()
        config.stt.device = device
        asked = []

        def measure(model, on, **kw):
            asked.append((model, on))
            if isinstance(measured, Exception):
                raise measured
            return measured

        monkeypatch.setattr(speed, "facts", lambda models: facts)
        monkeypatch.setattr(speed, "measure", measure)
        dialog = SettingsDialog(config, microphones=[], applications=[], running_engine=lambda: running)
        windows.append(dialog)
        assert dialog._facts is None  # nothing looked for before the tab is shown
        dialog._tabs.setCurrentWidget(dialog._engine_page)
        until(lambda: dialog._facts is not None and dialog._measuring is None)
        dialog.asked, dialog.until = asked, until
        return dialog

    yield show
    for dialog in windows:
        dialog.deleteLater()


def pick(combo, value):
    combo.setCurrentIndex(combo.findData(value))


def test_card_that_would_be_used(window):
    dialog = window(USABLE)
    assert f"sera utilisée : {CARD}" in dialog.device_state.text()
    assert "Pas encore mesurée" in dialog.speed_state.text() and dialog.asked == []
    pick(dialog.device, "cpu")
    assert "Le processeur sera utilisé." in dialog.device_state.text() and CARD in dialog.device_state.text()


def test_no_card(window):
    dialog = window(NO_CARD)
    assert "Aucune carte" in dialog.device_state.text() and "plus lent" in dialog.device_state.text()
    assert dialog.measure.isEnabled()
    pick(dialog.device, "cuda")
    assert "ne démarrera pas" in dialog.device_state.text()
    assert not dialog.measure.isEnabled()


def test_card_without_its_libraries(window):
    dialog = window(NO_LIBS)
    assert "libcublas.so.12" in dialog.device_state.text() and "Le processeur" in dialog.device_state.text()


def test_the_model_in_use_on_the_card_is_measured_at_once(window):
    dialog = window(USABLE, speed.Speed(0.62, 5.2, True), running=loaded(FakeModel([])))
    assert "utilisée en ce moment" in dialog.device_state.text()
    assert dialog.asked == [("large-v3-turbo", "cuda")]
    assert "0,6 s sur la carte graphique pour une phrase de 5 s : rapide" in dialog.speed_state.text()


def test_speeds_measured_on_request_and_kept_per_choice(window):
    dialog = window(USABLE, speed.Speed(7.8, 5.2, False), device="cpu")
    dialog.measure.click()
    assert not dialog.measure.isEnabled() and "en cours" in dialog.speed_state.text()
    dialog.until(lambda: dialog._measuring is None)
    assert dialog.asked == [("large-v3-turbo", "cpu")]
    assert "7,8 s sur le processeur" in dialog.speed_state.text() and "lent" in dialog.speed_state.text()
    pick(dialog.model, "small")
    assert "Pas encore mesurée" in dialog.speed_state.text()
    pick(dialog.model, "large-v3-turbo")
    assert "7,8 s" in dialog.speed_state.text()


def test_a_download_is_announced_with_its_size(window):
    dialog = window(USABLE, speed.TooBig("CUDA failed with error out of memory"))
    pick(dialog.model, "large-v3")
    assert dialog.measure.text() == "Télécharger (3,1 Go) et mesurer"
    dialog.measure.click()
    dialog.until(lambda: dialog._measuring is None)
    assert "ne suffit pas pour ce modèle" in dialog.device_state.text()
    assert "sera utilisée" not in dialog.device_state.text() and dialog.speed_state.text() == ""
    assert dialog.measure.text() == "Mesurer"  # downloaded all the same


def test_a_failed_measurement_is_said(window):
    dialog = window(USABLE, RuntimeError("pas de <réseau>"))
    dialog.measure.click()
    dialog.until(lambda: dialog._measuring is None)
    assert "pas de &lt;réseau&gt;" in dialog.speed_state.text()


def test_nothing_looked_for_with_the_cloud(qapp, monkeypatch):
    from orapheo.ui.settings import SettingsDialog

    config = Config()
    config.stt.engine = "openai"
    dialog = SettingsDialog(config, microphones=[], applications=[])
    dialog._tabs.setCurrentWidget(dialog._engine_page)
    assert not dialog._looking
    pick(dialog.engine, "local")
    assert dialog._looking
    dialog.deleteLater()


def test_brief_transcription_on_a_short_window(monkeypatch):
    """The sound padded to the window asked for, one greedy pass, the scores as faster-whisper's."""
    from types import SimpleNamespace

    import ctranslate2
    import faster_whisper.tokenizer

    seen = {}

    def generate(encoded, prompts, **options):
        seen.update(prompts=prompts, options=options)
        return [SimpleNamespace(sequences_ids=[[7, 8, 9]], scores=[-0.4], no_speech_prob=0.02)]

    tokenizer = SimpleNamespace(sot_sequence=[1, 2, 3], no_timestamps=4, decode=lambda ids: " Plus bas.")
    monkeypatch.setattr(faster_whisper.tokenizer, "Tokenizer", lambda *a, **kw: tokenizer)
    monkeypatch.setattr(ctranslate2.StorageView, "from_array", lambda a: seen.update(shape=a.shape) or a)
    engine = FasterWhisperEngine()
    engine._model = SimpleNamespace(
        hf_tokenizer=None,
        feature_extractor=lambda audio, padding: np.ones((128, len(audio) // 160), dtype=np.float32),
        model=SimpleNamespace(is_multilingual=True, encode=lambda f: f, generate=generate),
    )
    details = {}
    text = engine.transcribe_brief(np.zeros(16000, dtype=np.float32), window_s=15.0, details=details)
    assert text == "Plus bas." and seen["shape"] == (1, 128, 1500)
    assert seen["prompts"] == [[1, 2, 3, 4]] and seen["options"]["beam_size"] == 1
    assert details == {"avg_logprob": pytest.approx(-0.3), "no_speech_prob": 0.02}
    engine.transcribe_brief(np.zeros(16000, dtype=np.float32))
    assert seen["shape"] == (1, 128, 3000)
    assert engine.transcribe_brief(np.zeros(0, dtype=np.float32)) == ""
