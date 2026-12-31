"""The guide of the first launch: what it says, the recorded sentences, the voice's download, the
pages (starting_wizard_plan.md)."""

import errno
import json
import threading
import time
import types

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from orapheo.audio import level
from orapheo.audio.capture import CaptureError
from orapheo.config import (
    LANGUAGE_VOICES,
    Config,
    load_config,
    resolve_llm_api_key,
    save_config,
    store_llm_api_key,
)
from orapheo.dictation.pipeline import Stage as Doing
from orapheo.dictation.pipeline import Status
from orapheo.openrouter_account import Account, AccountError, Step
from orapheo.translations import set_language, tr
from orapheo.tts import openrouter_ready
from orapheo.tts.azure import OnlineVoiceError
from orapheo.ui import wizard as ui
from orapheo.ui import wizard_dictation as dictation_ui
from orapheo.ui import wizard_hearing as hearing_ui
from orapheo.ui import wizard_parts as parts
from orapheo.wizard import download as download_module
from orapheo.wizard import ear as ear_module
from orapheo.wizard import state as wizard_state
from orapheo.wizard import texts
from orapheo.wizard.download import Download, Progress
from orapheo.wizard.hearing import Choice
from orapheo.wizard.voice import (
    RATE,
    SOUNDS,
    GuideEngine,
    Stage,
    VoicePreparation,
    VoiceSpeed,
    read_sound,
    recordings,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# --- what it says --------------------------------------------------------------------------------


@pytest.mark.parametrize("language", sorted(texts.VOICES))
def test_every_recorded_sentence_is_the_one_shown(language):
    """A text or a translation changed: record it again (scripts/record_wizard.py)."""
    set_language(language)
    index = json.loads((SOUNDS / language / "index.json").read_text(encoding="utf-8"))
    assert index == {key: tr(text) for key, text in texts.RECORDED.items()}
    for path in recordings(language).values():
        audio = read_sound(path)
        assert 1.0 < len(audio) / RATE < 20.0
        assert 0.1 < np.abs(audio).max() <= 1.0


def test_a_text_changed_since_is_not_said_by_an_old_recording():
    engine = GuideEngine("fr")
    assert engine.can_say(texts.HELLO)
    assert not engine.can_say(texts.HELLO + " Ça va ?")
    assert list(engine.stream("Une phrase nouvelle.", threading.Event())) == []


def test_quotes_are_not_read():
    assert texts.spoken(texts.HEAR_ME) == "Si vous m'entendez, cliquez sur le bouton Oui, j'entends."
    assert texts.spoken("click the button “Yes, I hear you”.") == "click the button Yes, I hear you."


class FakeVoice:
    sample_rate = RATE

    def __init__(self, seconds=2.0, taken=0.0):
        self.seconds, self.taken, self.texts = seconds, taken, []

    def load(self): ...

    def stream(self, text, stop):
        self.texts.append(text)
        time.sleep(self.taken)
        yield np.full(int(self.seconds * RATE), 0.1, dtype=np.float32)


def test_live_voice_reads_what_is_not_recorded_and_is_measured():
    engine = GuideEngine("fr")
    engine.live = voice = FakeVoice(seconds=0.1, taken=0.2)
    assert len(list(engine.stream(texts.HELLO, threading.Event()))) == 1
    assert voice.texts == []  # recorded: the recording
    list(engine.stream("Il est 10:30.", threading.Event()))
    assert voice.texts == ["Il est dix heures trente."]
    assert engine.speed.factor < 1 and not engine.speed.fluent
    assert engine.speed.first_sound_s >= 0.2


# --- download ------------------------------------------------------------------------------------


@pytest.fixture
def hub(monkeypatch):
    """huggingface_hub: files present or not, their progress reported by two bars."""
    present, asked = {"voice"}, []

    def hf_hub_download(
        repository, file, *, revision=None, local_files_only=False, dry_run=False, tqdm_class=None
    ):
        if local_files_only:
            if file not in present:
                raise FileNotFoundError(file)
            return file
        if dry_run:
            return types.SimpleNamespace(file_size=1000)
        asked.append(file)
        for name in ("reconstructing file", "downloading bytes"):
            with tqdm_class(total=1000, desc=name) as bar:
                for _ in range(4):
                    bar.update(250)
                    hub.seen.append(hub.download.progress().done)
        present.add(file)
        return file

    hub = types.SimpleNamespace(present=present, asked=asked, seen=[], download=None)
    monkeypatch.setattr("huggingface_hub.hf_hub_download", hf_hub_download)
    return hub


def test_only_missing_files_are_downloaded_and_counted_once(hub):
    files = [("r", "voice", "v1"), ("r", "model", "v1"), ("r", "words", None)]
    hub.download = Download(lambda: files)
    hub.download.run()
    assert hub.asked == ["model", "words"]
    assert hub.seen == sorted(hub.seen) and hub.seen[3:8] == [1000] * 5  # the second bar: the same bytes
    assert hub.download.progress() == Progress(2000, 2000)
    hub.download.run()  # all there: nothing asked
    assert hub.asked == ["model", "words"] and hub.download.progress().total == 0


def test_a_silent_connection_is_told():
    now = [0.0]
    download = Download(lambda: [], clock=lambda: now[0])
    download._running = True
    assert not download.progress().stalled
    now[0] = download_module.STALLED_S + 1
    assert download.progress().stalled
    download._received(10, 100)
    assert not download.progress().stalled


def test_preparation_fails_then_succeeds():
    class Flaky:
        tries = 0

        def progress(self):
            return Progress()

        def run(self):
            self.tries += 1
            if self.tries == 1:
                raise OSError(errno.ENOSPC, "No space left on device")

    voice = FakeVoice()
    preparation = VoicePreparation("en", engine_factory=lambda: voice, download=Flaky())
    assert preparation.voice == texts.VOICES["en"]
    preparation.start()
    preparation._thread.join(5)
    assert preparation.stage is Stage.FAILED and "place" in ui.explain(preparation.error)
    preparation.start()
    preparation._thread.join(5)
    assert preparation.stage is Stage.READY and preparation.engine is voice


def test_reasons_told_to_the_user():
    class ConnectError(Exception): ...

    try:
        try:
            raise ConnectError("name resolution")
        except ConnectError as exc:
            raise RuntimeError("not found in the cache") from exc
    except RuntimeError as exc:
        assert "Internet" in ui.explain(exc)
    assert "installée" in ui.explain(ImportError("pocket_tts"))
    assert ui.explain(ValueError("bizarre")) == "ValueError : bizarre"


# --- state ---------------------------------------------------------------------------------------


def test_state_kept_and_a_damaged_file_ignored(tmp_path):
    path = tmp_path / "w" / "wizard.json"
    assert wizard_state.load(path) == wizard_state.WizardState()
    wizard_state.save(wizard_state.WizardState("voice", True), path)
    assert wizard_state.load(path) == wizard_state.WizardState("voice", True)
    path.write_text("{")
    assert wizard_state.load(path) == wizard_state.WizardState()


@pytest.mark.parametrize(
    ("files", "state", "expected"),
    [
        ([], None, "FIRST"),
        (["actions.jsonl"], None, "NO"),  # an update: Orapheo was used before the guide existed
        (["latency.csv"], None, "NO"),
        ([], ("voice",), "ASK"),
        (["latency.csv"], ("dictation",), "ASK"),  # dictated in the guide itself
        ([], ("voice", False, False, True), "GO_ON"),
        ([], ("voice", False, True), "NO"),  # left for Orapheo itself
        ([], ("",), "NO"),
        (["update.json"], ("voice",), "NO"),
    ],
)
def test_the_guide_opens_at_the_first_launch_only(tmp_path, files, state, expected):
    for name in files:
        (tmp_path / name).touch()
    path = tmp_path / "wizard.json"
    if state is not None:
        wizard_state.save(wizard_state.WizardState(*state), path)
    assert wizard_state.opening(path) is wizard_state.Opening[expected]


def test_state_of_the_first_version_still_read(tmp_path):
    path = tmp_path / "wizard.json"
    path.write_text('{"page": "mic", "silent": false, "finished": false}')
    assert wizard_state.load(path) == wizard_state.WizardState("mic")


# --- the window ----------------------------------------------------------------------------------


class FakeSpeaker:
    """Says each line at once; ``refuses``: the output takes no sound."""

    made: list = []  # noqa: RUF012
    refuses = False

    def __init__(self, engine, output):
        self.engine, self.output, self.said, self.failure, self.closed = engine, output, [], "", False
        FakeSpeaker.made.append(self)

    busy = False

    def start(self): ...

    def say(self, text):
        self.said.append(text)
        self.failure = "Invalid device" if FakeSpeaker.refuses else ""
        if self.engine.live is not None and not FakeSpeaker.refuses:
            list(self.engine.stream(text, threading.Event()))

    def stop(self): ...

    def close(self):
        self.closed = True


class FakePreparation:
    def __init__(self, language):
        self.language, self.stage, self.error, self.engine = language, Stage.DOWNLOADING, None, None
        self.progress, self.starts = Progress(50_000_000, 200_000_000), 0

    def start(self):
        self.starts += 1
        self.stage = Stage.DOWNLOADING

    def ready(self, voice=None):
        self.stage, self.engine = Stage.READY, voice or FakeVoice(seconds=20.0)

    def fail(self):
        self.stage, self.error = Stage.FAILED, ImportError("pocket_tts")


class FakeEar:
    """A microphone: ``hears`` gives, by name, the verdict of the meter (None: cannot be opened)."""

    hears: dict = {}  # noqa: RUF012
    listening: list = []  # noqa: RUF012

    def __init__(self, device):
        self.device = device
        self.meter = types.SimpleNamespace(read=self._read)

    def _read(self):
        assert self in FakeEar.listening
        verdict = FakeEar.hears.get(self.device, level.GOOD)
        voice = {level.LOW: -45.0, level.NOISY: -50.0, level.GOOD: -25.0}.get(verdict)
        return level.Reading(-60.0, -20.0, -60.0, voice, verdict, verdict)

    def start(self):
        if FakeEar.hears.get(self.device, "") is None:
            raise CaptureError("busy")
        FakeEar.listening.append(self)

    def stop(self):
        if self in FakeEar.listening:
            FakeEar.listening.remove(self)

    def take(self):
        return [(np.zeros(800, dtype=np.float32), 16_000)]

    def last(self, seconds):
        return np.ones(1600, dtype=np.float32), 16_000


class FakeSentence:
    """Over at once; ``silent``: nobody speaks."""

    silent = False

    def __init__(self):
        self.seconds, self.audio = 0.0, np.zeros(16_000, dtype=np.float32)

    def feed(self, chunk, rate):
        self.seconds += len(chunk) / rate

    @property
    def spoken(self):
        return not FakeSentence.silent and self.seconds > 0

    over = spoken


class FakeHearing(FakePreparation):
    text = "Demain, je dois appeler le dentiste à dix heures."

    def __init__(self, quiet):
        super().__init__("")
        self.quiet, self.choice, self.seconds = quiet, Choice("large-v3-turbo"), 0.42
        self.can_improve = self.closed = self.improved = False

    def improve(self):
        self.improved, self.can_improve, self.stage = True, False, Stage.DOWNLOADING

    def transcribe(self, audio, language):
        return FakeHearing.text, self.seconds

    def close(self):
        self.closed = True

    def ready(self, voice=None):
        super().ready(types.SimpleNamespace(language="fr", closed=False))

    def give_up(self):
        engine, self.engine = self.engine, None
        return engine


class FakeService:
    """The dictation: ``fails``: its loading raises."""

    made: list = []  # noqa: RUF012
    fails: Exception | None = None

    def __init__(self, config, on_status, *, engine=None):
        self.config, self.on_status, self.engine = config, on_status, engine
        self.speaker, self.started, self.stopped = None, False, None
        FakeService.made.append(self)

    def load(self):
        if FakeService.fails is not None:
            raise FakeService.fails

    def start(self):
        self.started = True

    def stop(self, *, keep_engine=False):
        self.stopped = keep_engine


@pytest.fixture
def opened(app, monkeypatch):
    monkeypatch.setattr(parts, "TICK_MS", 1)
    monkeypatch.setattr(hearing_ui, "LISTEN_MS", 1)
    monkeypatch.setattr(ui, "FOLLOW_MS", 5)
    monkeypatch.setattr(ui, "FIRST_WORDS_MS", 1)
    monkeypatch.setattr(dictation_ui, "ARRIVED_MS", 1)
    FakeSpeaker.made, FakeSpeaker.refuses = [], False
    FakeService.made, FakeService.fails = [], None
    FakeEar.hears, FakeEar.listening, FakeSentence.silent = {}, [], False
    for name in ("WORDS_S", "PAUSE_S", "DEAD_S"):
        monkeypatch.setattr(ear_module, name, 0.0)
    monkeypatch.setattr(ear_module, "NOTHING_S", 0.02)
    monkeypatch.setattr(hearing_ui, "OTHERS_S", 0.005)
    monkeypatch.setattr(hearing_ui, "SEARCH_S", 0.05)
    monkeypatch.setattr(hearing_ui, "SPEECH_WAITED_S", 0.02)
    windows = []

    def open_window(config=None, *, reopen=False, **kwargs):
        window = ui.WizardWindow(
            config or Config(language="fr"),
            outputs=lambda: ["Casque", "Écran HDMI"],
            session_to_reopen=lambda: reopen,
            speaker_factory=FakeSpeaker,
            preparation_factory=FakePreparation,
            ear_factory=FakeEar,
            sentence_factory=FakeSentence,
            hearing_factory=FakeHearing,
            service_factory=FakeService,
            **{
                "microphones": lambda: ["Micro interne", "Casque"],
                "keyboard_commands": lambda: [],
                **kwargs,
            },
        )
        windows.append(window)
        window.show()
        assert until(app, lambda: window.page is not None)
        return window

    yield open_window
    for window in windows:
        window.close()
        assert FakeEar.listening == []  # no microphone left open
        window.deleteLater()
    app.processEvents()


def until(app, condition, timeout=3.0):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)
    return bool(condition())


def said(window):
    return window.narrator.speaker.said


def shown(window):
    return [label.text() for label in window.subtitles.labels]


def test_from_the_first_words_to_the_live_voice(app, opened):
    window = opened()
    assert window.title.text() == "Bienvenue" and window.step.text() == "Étape 1 sur 10"
    assert until(app, lambda: len(said(window)) == 3)
    assert said(window) == shown(window) == [texts.HELLO, texts.GUIDE, texts.HEAR_ME]
    assert until(app, lambda: window.preparation is not None)  # downloaded from the first page on
    window.first.click()
    assert window.page.key == "voice" and wizard_state.load().page == "voice"
    assert window.preparation.starts == 1
    assert "50 Mo sur 200" in window.download_text.text() and window.download_bar.value() == 250
    assert until(app, lambda: shown(window) == [texts.WAITING])
    assert not window.first.isEnabled()
    window.preparation.ready()
    assert until(app, lambda: shown(window)[0] == texts.LIVE)
    assert until(app, lambda: "fois la vitesse de la parole" in window.page.speed.text())
    assert window.page.speed.text().startswith("✔")
    window.first.click()
    assert window.page.key == "voices" and window.step.text() == "Étape 3 sur 10"


def test_presentation_heard_before_the_live_voice_unless_skipped(app, opened):
    window = opened()
    window.go("voice")
    window.preparation.ready()
    window.first.click()  # « Passer la présentation »
    assert shown(window)[0] == texts.LIVE
    assert window.engine.live is window.preparation.engine  # at once: the first line needs it


def test_a_sentence_typed_by_the_user_is_read(app, opened):
    window = opened()
    window.go("voice")
    window.preparation.ready()
    assert not window.page.try_box.isVisible()  # only recordings so far: it could not be said
    window.first.click()
    assert shown(window) == [texts.LIVE, texts.LIVE_WHY, texts.TRY]
    assert until(app, lambda: window.engine.live is not None and window.page.try_box.isVisible())
    assert until(app, lambda: said(window)[-1:] == [texts.TRY])
    field = window.page.sentence
    field.setText("  ")
    QTest.keyClick(field, Qt.Key.Key_Return)
    field.setText("Fermer le guide")  # also a text of the app: read as it is typed, in any language
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert until(app, lambda: said(window)[-1:] == ["Fermer le guide"])
    assert said(window)[-2] == texts.TRY  # nothing said for an empty field
    assert window.page.key == "voice"  # Enter did not press « Continuer »
    assert shown(window) == [texts.LIVE, texts.LIVE_WHY, texts.TRY]
    window.cut.click()
    assert until(app, lambda: not window.page.try_box.isEnabled())


def test_voice_that_cannot_be_prepared(app, opened):
    window = opened()
    window.go("voice")
    window.preparation.fail()
    assert until(app, lambda: shown(window) == [texts.FAILED])
    assert "pas installée" in window.download_text.text() and window.retry.isVisible()
    window.retry.click()
    assert until(app, lambda: shown(window) == [texts.WAITING])
    window.preparation.fail()
    assert until(app, lambda: shown(window) == [texts.FAILED])
    window.first.click()  # « Continuer par écrit »
    assert window.page.key == "voices" and window.narrator.silent
    assert shown(window) == [texts.CHOICE_NO_VOICE, texts.CHOICE_ONLINE]
    window.first.click()  # « Continuer par écrit »
    assert window.page.key == "mic" and window.narrator.silent


def test_another_output_is_heard_at_once_and_kept(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    window = opened(config_path=path)
    window.second.click()  # « Je n'entends rien »
    assert window.page.help.isVisible()
    box = window.page.outputs
    assert [box.itemText(i) for i in range(box.count())][1:] == ["Casque", "Écran HDMI"]
    box.setCurrentIndex(1)
    box.activated.emit(1)
    assert window.narrator.speaker.output == "Casque"
    assert until(app, lambda: said(window) == [texts.HEAR_ME_NOW])
    window.first.click()
    assert load_config(path).tts.output_device == "Casque"


def test_output_that_refuses_the_sound_is_told(app, opened):
    FakeSpeaker.refuses = True
    window = opened()
    assert until(app, lambda: window.page.problem.isVisible())
    assert "Invalid device" in window.page.problem.text() and window.page.outputs.isVisible()


def test_without_the_voice_the_guide_stays_written(app, opened):
    window = opened()
    window.second.click()
    window.page._without_voice()
    assert window.page.key == "mic" and window.cut.text() == "Remettre la voix"
    before = len(said(window))
    assert until(app, lambda: shown(window) == [texts.MIC_GOOD, texts.MIC_NEXT])
    assert len(said(window)) == before and window.preparation is None
    assert window.hearing.starts == 1  # not waiting for a voice nobody wants
    assert wizard_state.load().silent


def test_voice_cut_and_put_back(app, opened):
    window = opened()
    assert until(app, lambda: len(said(window)) == 3)
    window.cut.click()
    assert window.narrator.silent and not window.repeat.isEnabled()
    window.cut.click()
    assert until(app, lambda: len(said(window)) == 6)


def test_language_changed(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    window = opened(config_path=path)
    assert until(app, lambda: window.preparation is not None)
    window.language.setCurrentIndex(window.language.findData("en"))
    assert window.title.text() == "Welcome" and window.first.text() == "Yes, I hear you"
    assert window.engine.language == "en"
    assert until(app, lambda: window.preparation.language == "en")  # another voice is needed
    assert said(window)[0].startswith("Hello")
    window.first.click()
    config = load_config(path)
    assert (config.language, config.tts.voice) == ("en", LANGUAGE_VOICES["en"])
    set_language("fr")


def test_nothing_changed_nothing_written(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    config = Config(language="en")
    save_config(config, path)
    before = path.read_text()
    window = opened(load_config(path), config_path=path)
    window.first.click()
    assert path.read_text() == before


def test_session_to_reopen_is_said_once(app, opened):
    window = opened(reopen=True)
    window.first.click()
    assert shown(window) == [texts.SESSION] and window.second.text() == "Fermer le guide"
    window.first.click()
    assert window.page.key == "voice"


def test_starts_again_where_the_user_stopped(app, opened):
    wizard_state.save(wizard_state.WizardState("voice"))
    window = opened()
    assert window.page.key == "voice" and window.preparation.starts == 1


def test_slow_computer(app, opened):
    window = opened()
    window.go("voice")
    window.preparation.ready()
    window.first.click()
    assert until(app, lambda: window.page._speed is not None)
    window.page._speed = None
    window.engine.speed = VoiceSpeed(1.0, 0.8)
    window.page.told()
    window.engine.speed = VoiceSpeed(1.0, 3.0)  # a sentence of the user's: not a measure
    window.page.told()
    assert "0,8 fois" in window.page.speed.text() and "✔" not in window.page.speed.text()
    window.second.click()  # « J'entends mal »
    assert "trop lentement" in window.page.advice_text.text() and window.page.advice.isVisible()


# --- the microphone and the transcription ----------------------------------------------------------


def at(app, window, page):
    """The guide on ``page``, its voice ready."""
    window.go(page)
    window.preparation.ready()
    return window.page


def test_the_transcription_is_prepared_after_the_voice(app, opened):
    window = opened()
    window.go("voice")
    assert until(app, lambda: "50 Mo sur 200" in window.download_text.text()) and window.hearing is None
    window.preparation.ready()
    assert until(app, lambda: window.hearing is not None and window.hearing.starts == 1)
    window.hearing.progress = Progress(300_000_000, 1_620_000_000, left_s=130)
    assert until(app, lambda: "transcription : 300 Mo sur 1620" in window.download_text.text())
    assert window.download_text.text().endswith("(encore 2 min environ)")
    window.first.click()  # the voice page goes on, whatever the other download does
    assert until(app, lambda: shown(window)[0] == texts.LIVE)
    window.close()
    assert window.hearing.closed


def test_microphone_that_hears_well(app, opened, monkeypatch):
    played = []
    monkeypatch.setattr(hearing_ui, "play_back", lambda *args: played.append(args))
    window = opened()
    page = at(app, window, "mic")
    assert shown(window) == [texts.MIC_TURN, texts.MIC_SPEAK] and not page.replay.isVisible()
    assert until(app, lambda: shown(window) == [texts.MIC_GOOD, texts.MIC_NEXT])
    assert FakeEar.listening == [] and page.replay.isVisible()
    page._play()
    assert len(played) == 1 and len(played[0][0]) == 1600
    window.first.click()
    assert window.page.key == "transcription"


def test_the_guide_never_listens_while_it_speaks(app, opened):
    FakeEar.hears = {None: level.OPENING}  # never a verdict
    window = opened()
    at(app, window, "mic")
    assert until(app, lambda: len(FakeEar.listening) == 1)
    assert not window.narrator.speaking
    window.repeat.click()
    assert until(app, lambda: said(window)[-1:] == [texts.MIC_TURN])
    assert FakeEar.listening == []
    assert until(app, lambda: len(FakeEar.listening) == 1)  # said again, it listens again
    window.go("sound")
    assert FakeEar.listening == []


def test_faint_voice_is_told_once(app, opened):
    FakeEar.hears = {None: level.LOW}
    window = opened()
    at(app, window, "mic")
    assert until(app, lambda: shown(window) == [texts.MIC_LOW])
    assert window.first.text() == "Continuer quand même"
    assert until(app, lambda: len(FakeEar.listening) == 1)
    until(app, lambda: False, timeout=0.1)
    assert said(window).count(texts.MIC_LOW) == 1 and len(FakeEar.listening) == 1  # the bar still moves
    FakeEar.hears = {None: level.WAITING}  # a silence: this microphone works, no other is looked for
    until(app, lambda: False, timeout=0.1)
    assert texts.MIC_SEARCH not in said(window) and texts.MIC_NOTHING not in said(window)
    FakeEar.hears = {}
    assert until(app, lambda: shown(window) == [texts.MIC_GOOD, texts.MIC_NEXT])


def test_the_microphone_that_hears_the_user_is_found(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    FakeEar.hears = {None: level.MUTED, "Micro interne": None, "Casque": level.GOOD}
    window = opened(config_path=path)
    page = at(app, window, "mic")
    assert until(app, lambda: texts.MIC_SEARCH in said(window))
    assert until(app, lambda: texts.MIC_FOUND in said(window))
    assert window.config.audio.input_device == page.choice.currentData() == "Casque"
    assert until(app, lambda: shown(window) == [texts.MIC_GOOD, texts.MIC_NEXT])
    window.first.click()
    assert load_config(path).audio.input_device == "Casque"


def test_no_microphone_hears_anything(app, opened):
    FakeEar.hears = {None: level.WAITING, "Micro interne": level.WAITING, "Casque": level.MUTED}
    window = opened()
    at(app, window, "mic")
    assert until(app, lambda: texts.MIC_NOTHING in said(window))
    assert until(app, lambda: len(FakeEar.listening) == 1)
    until(app, lambda: False, timeout=0.1)
    assert said(window).count(texts.MIC_NOTHING) == said(window).count(texts.MIC_SEARCH) == 1


def test_without_any_microphone(app, opened):
    names = []
    window = opened(microphones=lambda: names)
    at(app, window, "mic")
    assert shown(window) == [texts.MIC_NONE] and window.first.text() == "Chercher à nouveau"
    names.append("Casque")
    window.first.click()
    assert until(app, lambda: shown(window) == [texts.MIC_GOOD, texts.MIC_NEXT])


def test_a_sentence_is_written(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    window = opened(config_path=path)
    page = at(app, window, "transcription")
    assert shown(window) == [texts.WRITE_WAIT] and not window.first.isEnabled()
    assert until(app, lambda: window.hearing is not None)
    window.hearing.choice = Choice("small")
    window.hearing.ready()
    assert until(app, lambda: shown(window) == [texts.WRITE_RESULT, texts.WRITE_OFFER])
    assert texts.WRITE_SAY in said(window)
    assert page.written.text() == FakeHearing.text
    assert page.speed.text() == "✔ Écrit en 0,4 s, sur votre ordinateur."
    assert FakeEar.listening == []
    window.first.click()  # « C'est bien ça »
    assert window.page.key == "dictation" and wizard_state.load().page == "dictation"
    stt = load_config(path).stt
    assert (stt.engine, stt.model, stt.device) == ("local", "small", "auto")


def test_another_sentence_as_often_as_wanted(app, opened, monkeypatch):
    """The first one was given by the guide: read back, it proves little."""
    window = opened()
    page = at(app, window, "transcription")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    assert until(app, lambda: shown(window) == [texts.WRITE_RESULT, texts.WRITE_OFFER])
    for sentence in ("Le chat dort sur le radiateur.", "Il pleut depuis ce matin."):
        monkeypatch.setattr(FakeHearing, "text", sentence)
        assert page.other.isVisible()
        page.other.click()
        assert shown(window) == [texts.WRITE_OTHER]
        assert page.written.text() == "" and not page.other.isVisible()
        assert until(app, lambda: shown(window) == [texts.WRITE_RESULT])  # not offered aloud again
        assert page.written.text() == sentence
    window.first.click()
    assert window.page.key == "dictation"


def test_badly_written(app, opened):
    window = opened()
    page = at(app, window, "transcription")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    window.hearing.can_improve, window.hearing.seconds = True, 4.0
    assert until(app, lambda: shown(window) == [texts.WRITE_RESULT, texts.WRITE_SLOW, texts.WRITE_OFFER])
    window.second.click()  # « Ce n'est pas ça »
    assert shown(window) == [texts.WRITE_WRONG] and page.help.isVisible() and page.better.isVisible()
    assert not page.other.isVisible()
    page._improve()
    assert window.hearing.improved and shown(window) == [texts.WRITE_WAIT] and page.written.text() == ""
    window.hearing.ready()
    assert until(app, lambda: page.written.text() == FakeHearing.text)


def test_nothing_said_is_not_transcribed(app, opened):
    FakeSentence.silent = True
    window = opened()
    page = at(app, window, "transcription")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    assert until(app, lambda: "Aucune parole" in page.speed.text())  # after a second try
    assert said(window).count(texts.WRITE_NOTHING) == 1 and page.help.isVisible()
    assert page.written.text() == "" and FakeEar.listening == []


def test_transcription_that_cannot_be_prepared(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    window = opened(config_path=path)
    at(app, window, "transcription")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.fail()
    assert until(app, lambda: shown(window) == [texts.WRITE_FAILED])
    assert "transcription n'a pas pu" in window.download_text.text() and window.retry.isVisible()
    window.retry.click()
    assert window.hearing.starts == 2 and shown(window) == [texts.WRITE_WAIT]
    window.hearing.fail()
    assert until(app, lambda: shown(window) == [texts.WRITE_FAILED])
    window.first.click()
    assert window.page.key == "end" and not path.exists()  # no model tried: none written


def test_started_again_on_a_page_whose_lines_need_the_voice(app, opened):
    """The computer's voice is not loaded yet: the lines wait for it."""
    wizard_state.save(wizard_state.WizardState("mic"))
    window = opened()
    assert window.page.key == "mic" and window.preparation.starts == 1
    until(app, lambda: False, timeout=0.05)
    assert said(window) == [] and FakeEar.listening == []
    window.preparation.ready()
    assert until(app, lambda: said(window)[:2] == [texts.MIC_TURN, texts.MIC_SPEAK])


# --- the dictation -------------------------------------------------------------------------------


HOLD = "Tenez la touche Contrôle de droite enfoncée, dites une phrase, puis relâchez."


def at_the_key(app, opened, **kwargs):
    """The page of the dictation, the service started; the user is asked to hold the key."""
    window = opened(**kwargs)
    page = at(app, window, "dictation")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    assert shown(window) == [texts.PUNCTUATION, texts.PUNCTUATION_ASK] and page.examples.isVisible()
    window.first.click()  # « Automatique »
    assert until(app, lambda: page._part == "key")
    return window, page, FakeService.made[-1]


def dictate(page, service, text):
    """The key held, a sentence said, the text typed where the cursor is."""
    page.wizard.isActiveWindow = lambda: True  # offscreen, no window manager says so
    service.on_status(Status(Doing.LISTENING))
    service.on_status(Status(Doing.PROCESSING))
    if text:
        page.field.insertPlainText(text)
    service.on_status(Status(Doing.TYPED, text="Bonjour.", latency_s=0.42))


def test_from_the_punctuation_to_the_first_dictation(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    window, page, service = at_the_key(app, opened, config_path=path)
    assert load_config(path).dictation.punctuation == "auto"
    assert service.started and service.engine is window.hearing.engine
    assert service.config.hotkey.command_key == "" and window.config.hotkey.command_key  # its copy only
    assert shown(window) == [HOLD, texts.HOLD_WHERE] and page.keyboard.isVisible()
    assert not window.download.isVisible()  # « the transcription is ready »: known
    page.wizard.isActiveWindow = lambda: True
    service.on_status(Status(Doing.LISTENING))
    assert until(app, lambda: page.keyboard.held)
    service.on_status(Status(Doing.PROCESSING))
    page.field.insertPlainText("Bonjour.")
    service.on_status(Status(Doing.TYPED, text="Bonjour.", latency_s=0.42))
    assert until(app, lambda: shown(window) == [texts.DICTATION_DONE, texts.DICTATION_TRY])
    assert not page.keyboard.held and page.status.text() == "✔ Écrit 0,4 s après la fin de l'appui."
    assert page.editor.isVisible() and not page.other_key.isVisible()
    window.first.click()
    assert window.page.key == "end" and shown(window)[0] == texts.READY
    assert service.stopped is None  # it goes on: another application can be tried
    engine = window.hearing.engine
    window.first.click()  # « Terminer »
    assert service.stopped is True and window.engine_left is engine  # kept for Orapheo
    assert wizard_state.load().page == ""


def test_the_guide_hushes_when_the_key_is_held(app, opened):
    window, _page, service = at_the_key(app, opened)
    window.narrator.speaker.busy = True
    window.tell(texts.HOLD_WHERE, texts.DICTATION_TRY)
    window.narrator.speaker.stop = lambda: True
    answers = []
    thread = threading.Thread(target=lambda: answers.append(service.speaker.stop()))  # the key's
    thread.start()
    thread.join(2)
    assert answers == [True] and not service.speaker.busy  # what was heard just before is dropped
    window.narrator.speaker.busy = False
    count = len(said(window))
    until(app, lambda: False, timeout=0.05)
    assert len(said(window)) == count  # the next line does not come over the user's words


def test_text_that_does_not_arrive_is_told(app, opened):
    window, page, service = at_the_key(app, opened)
    dictate(page, service, "")
    assert until(app, lambda: shown(window) == [texts.DICTATION_LOST])
    assert not window.dictation.worked
    dictate(page, service, "Bonjour.")
    assert until(app, lambda: window.dictation.worked)


def test_dictated_in_another_application_at_once(app, opened):
    window, page, service = at_the_key(app, opened)
    page.wizard.isActiveWindow = lambda: False
    service.on_status(Status(Doing.LISTENING))
    service.on_status(Status(Doing.TYPED, text="Bonjour."))
    assert until(app, lambda: window.dictation.worked and page.editor.isVisible())


def test_key_tapped_or_nothing_said(app, opened):
    window, _page, service = at_the_key(app, opened)
    for _ in range(2):
        service.on_status(Status(Doing.LISTENING))
        service.on_status(Status(Doing.CANCELLED))
    assert until(app, lambda: shown(window) == [texts.HOLD_LONGER])
    service.on_status(Status(Doing.LISTENING))
    service.on_status(Status(Doing.NO_SPEECH))
    assert until(app, lambda: shown(window) == [texts.DICTATION_NOTHING])


def test_key_not_seen_then_another_one(app, opened, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation_ui, "KEY_WAITED_MS", 5)
    path = tmp_path / "config.toml"
    window, page, service = at_the_key(app, opened, config_path=path)
    assert until(app, lambda: page.keys.isVisible())
    assert shown(window) == [texts.named(texts.HOLD_UNSEEN, "KEY_RIGHTCTRL")]
    assert page.keys.findData("KEY_RIGHTSHIFT") < 0  # the commands' key
    page.keys.setCurrentIndex(page.keys.findData("KEY_RIGHTALT"))
    page.keys.activated.emit(page.keys.currentIndex())
    assert until(app, lambda: page._part == "key" and len(FakeService.made) == 2)
    assert service.stopped is True and FakeService.made[1].config.hotkey.dictation_key == "KEY_RIGHTALT"
    assert "Alt Gr" in shown(window)[0] and page.keyboard.key == "KEY_RIGHTALT"
    assert load_config(path).hotkey.dictation_key == "KEY_RIGHTALT"


def test_every_key_offered_is_drawn_and_named():
    from orapheo.config import HOTKEYS

    keys = {name for name, _label in HOTKEYS}
    assert keys == set(texts.KEYS) == set(dictation_ui.KeyboardView.KEYS)


def test_keyboard_access_missing(app, opened):
    commands = ["sudo usermod -aG input $USER"]
    window = opened(keyboard_commands=lambda: commands)
    page = at(app, window, "dictation")
    assert shown(window) == [texts.ACCESS, texts.ACCESS_HOW]
    assert page.command_text.toPlainText() == commands[0]
    window.first.click()  # « C'est fait », and it is not
    assert page.problem.isVisible()
    commands.clear()
    window.first.click()
    assert shown(window) == [texts.PUNCTUATION, texts.PUNCTUATION_ASK] and not page.commands.isVisible()


def test_session_to_reopen_before_dictating(app, opened):
    window = opened(reopen=True, keyboard_commands=lambda: ["sudo usermod -aG input $USER"])
    at(app, window, "dictation")
    assert shown(window) == [texts.SESSION] and wizard_state.load().page == "dictation"


def test_another_orapheo_running(app, opened):
    alone = [False]
    window = opened(alone=lambda: alone[0])
    page = at(app, window, "dictation")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    window.second.click()  # « Je la dicte »
    assert window.config.dictation.punctuation == "dictee"
    assert shown(window) == [texts.ALREADY_RUNNING] and FakeService.made == []
    alone[0] = True
    window.first.click()
    assert until(app, lambda: page._part == "key")


def test_dictation_that_cannot_start(app, opened):
    window = opened()
    page = at(app, window, "dictation")
    assert until(app, lambda: window.hearing is not None)
    window.hearing.ready()
    FakeService.fails = CaptureError("Cannot open microphone")
    window.first.click()
    assert until(app, lambda: shown(window) == [texts.DICTATION_FAILED])
    assert "Cannot open microphone" in page.problem.text()
    FakeService.fails = None
    window.first.click()
    assert until(app, lambda: page._part == "key")


def test_dictation_waits_for_the_model_chosen_before(app, opened):
    config = Config(language="fr")
    config.stt.model, config.stt.device = "small", "cpu"
    window = opened(config)
    page = at(app, window, "dictation")
    window.first.click()
    assert shown(window) == [texts.WRITE_WAIT]
    assert until(app, lambda: window.hearing is not None)
    assert window.hearing.choice == Choice("small", "cpu")  # not chosen again
    window.hearing.ready()
    assert until(app, lambda: page._part == "key")


def test_microphone_checked_again_stops_the_dictation(app, opened):
    window, _page, service = at_the_key(app, opened)
    window.back.click()
    assert shown(window) == [texts.PUNCTUATION, texts.PUNCTUATION_ASK] and service.stopped is True
    window.back.click()
    assert window.page.key == "transcription" and not window.dictation.running


def test_guide_closed_without_a_dictation_starts_nothing(app, opened):
    window, _page, service = at_the_key(app, opened)
    window.close()
    assert service.stopped is True and window.engine_left is None and window.hearing.closed


def test_editor_opened_on_request(app, opened):
    asked = []
    _window, page, service = at_the_key(app, opened, open_editor=lambda: asked.append(1))
    dictate(page, service, "Bonjour.")
    assert until(app, lambda: page.editor.isVisible())
    page.editor.click()
    assert until(app, lambda: "Cliquez dans l'éditeur" in page.status.text()) and asked == [1]


# --- the first launch, and again from the menu ---------------------------------------------------


def test_closed_before_its_end_the_user_says_what_then(app, opened):
    answers = [ui.Leave.STAY, ui.Leave.START]
    window = opened(first_launch=True, ask_leave=lambda parent: answers.pop(0))
    window.go("voice")
    window.close()
    assert window.isVisible() and not wizard_state.load().finished  # « Continuer le guide »
    window.close()
    assert not window.isVisible() and window.leave is ui.Leave.START
    assert wizard_state.load().finished  # in the menu from now on


def test_left_for_later_it_is_offered_at_the_next_launch(app, opened):
    window = opened(first_launch=True, ask_leave=lambda parent: ui.Leave.QUIT)
    window.go("voice")
    window.close()
    assert window.leave is ui.Leave.QUIT
    assert wizard_state.opening() is wizard_state.Opening.ASK


def test_no_question_once_the_user_dictated(app, opened):
    answers = [ui.Leave.STAY]  # asked once, before: the answer is not kept
    window, page, service = at_the_key(app, opened, first_launch=True, ask_leave=lambda parent: answers.pop())
    window.close()
    assert window.isVisible()
    dictate(page, service, "Bonjour.")
    assert until(app, lambda: window.dictation.worked)
    window.close()
    assert not window.isVisible() and window.leave is ui.Leave.START
    assert window.engine_left is not None and wizard_state.load().finished


def test_stopped_by_the_system_nothing_is_asked(app, opened):
    window = opened(first_launch=True, ask_leave=lambda parent: pytest.fail("asked"))
    window.go("voice")
    window.interrupted = True
    window.close()
    assert window.leave is ui.Leave.QUIT and wizard_state.opening() is wizard_state.Opening.ASK


def test_closed_to_reopen_the_session_it_goes_on_by_itself(app, opened):
    window = opened(first_launch=True, reopen=True, ask_leave=lambda parent: pytest.fail("asked"))
    assert until(app, lambda: window.page._must_reopen or window.first.click())
    window.second.click()
    assert not window.isVisible() and window.leave is ui.Leave.QUIT
    assert wizard_state.opening() is wizard_state.Opening.GO_ON
    assert opened(first_launch=True, ask_leave=lambda p: ui.Leave.QUIT).page.key == "voice"
    assert wizard_state.opening() is wizard_state.Opening.ASK  # once


def test_opened_again_any_page_can_be_chosen(app, opened):
    wizard_state.save(wizard_state.WizardState("mic", finished=True))
    config = Config(language="fr")
    config.stt.model, config.stt.device = "medium", "cpu"
    window = opened(config, again=True)
    assert window.page.key == "sound" and window.pages.isVisible() and not window.step.isVisible()
    window.pages.setCurrentIndex(window.pages.findText("Transcription"))
    window.pages.activated.emit(window.pages.currentIndex())
    assert window.page.key == "transcription"
    window.preparation.ready()
    assert until(app, lambda: window.hearing is not None)
    assert window.hearing.choice == Choice("medium", "cpu")  # the user's
    assert wizard_state.load() == wizard_state.WizardState("mic", finished=True)  # not followed
    window.close()
    assert not window.isVisible()


def test_opened_again_the_online_transcription_stays(app, opened, tmp_path):
    path = tmp_path / "config.toml"
    config = Config(language="fr")
    config.stt.engine = "cloud"
    save_config(config, path)
    window, page, service = at_the_key(app, opened, config=load_config(path), config_path=path, again=True)
    assert load_config(path).stt.engine == "cloud" and load_config(path).dictation.punctuation == "auto"
    dictate(page, service, "Bonjour.")
    assert until(app, lambda: window.dictation.worked)
    window.close()
    assert window.engine_left is not None
    window.engine_left = types.SimpleNamespace(close=lambda: closed.append(True))
    closed = []
    assert ui.engine_for_orapheo(window, path) is None and closed == [True]


@pytest.mark.parametrize("go_on", [True, False])
def test_first_launch_then_orapheo(app, monkeypatch, tmp_path, go_on):
    """The guide left on the way: gone on with, or Orapheo without it."""

    class Window(ui.QDialog):
        def __init__(self, config, config_path, *, first_launch):
            super().__init__()
            assert first_launch
            self.leave, self.engine_left, self.interrupted = ui.Leave.START, None, False
            made.append(self)
            ui.QTimer.singleShot(0, self.close)

    made = []
    monkeypatch.setattr(ui, "WizardWindow", Window)
    monkeypatch.setattr(ui, "ask_go_on", lambda: go_on)
    monkeypatch.setattr(
        "orapheo.instance.listen_to_show", lambda show: types.SimpleNamespace(stop=lambda: None)
    )
    monkeypatch.setattr("signal.signal", lambda *_: None)
    wizard_state.save(wizard_state.WizardState("voice"))
    assert ui.first_launch(app, tmp_path / "config.toml") == (True, None)
    assert len(made) == int(go_on) and wizard_state.load().finished is not go_on


# --- the choice of the voice, and the OpenRouter account ------------------------------------------


class FakeConnection:
    made: list = []  # noqa: RUF012

    def __init__(self):
        self.url, self.step, self.key, self.error, self.closed = "https://auth", Step.WAITING, "", "", False
        FakeConnection.made.append(self)

    def close(self):
        self.closed = True


class FakeTester(QWidget):
    finished = Signal()

    def __init__(self, settings):
        super().__init__()
        self.settings, self.button, self.stops, self.closed = settings, QPushButton(self), 0, False

    def stop(self):
        self.stops += 1

    def close_voices(self):
        self.closed = True


class FakeOnline:
    sample_rate = 44_100

    def __init__(self, config=None):
        self.said, self.fails = [], False

    def stream(self, text, stop):
        if self.fails:
            raise OnlineVoiceError("quota")
        self.said.append(text)
        yield np.zeros(441, dtype=np.float32)


@pytest.fixture
def choice(app, opened, tmp_path, monkeypatch):
    """The guide on the page of the choice of the voice."""
    monkeypatch.delenv("ORAPHEO_LLM_API_KEY", raising=False)
    monkeypatch.setattr(FakeConnection, "made", [])
    asked, pages, answers = [], [], {}

    def look_up(key, base):
        asked.append(key)
        if key in answers:
            raise answers[key]
        return Account(44, 50)

    def open_choice(config=None, *, voice=True, **kwargs):
        window = opened(
            config,
            config_path=tmp_path / "config.toml",
            connection_factory=FakeConnection,
            account_lookup=look_up,
            voice_tester=FakeTester,
            online_factory=FakeOnline,
            open_page=pages.append,
            **kwargs,
        )
        window.go("voices")
        window.preparation.ready() if voice else window.preparation.fail()
        window.go("voices")
        window.asked, window.opened_pages, window.answers = asked, pages, answers
        return window

    return open_choice


def test_the_computers_voice_kept(app, choice, tmp_path):
    window = choice()
    assert shown(window) == [texts.CHOICE_KEEP, texts.CHOICE_ONLINE]
    window.first.click()  # « Garder cette voix »
    assert window.page.key == "mic"
    window.page.back()
    assert window.page.key == "voices"
    window.back.click()
    assert window.page.key == "voice"


def test_in_english_the_voice_kept_is_the_one_heard(app, choice, tmp_path):
    set_language("en")
    save_config(Config(language="en"), tmp_path / "config.toml")
    window = choice(load_config(tmp_path / "config.toml"))
    window.first.click()
    saved = load_config(tmp_path / "config.toml").tts
    assert (saved.voice, saved.fallback_voice) == ("anna", "anna")
    window.config.language = "fr"  # the language changed afterwards: its own voice
    window.save()
    assert load_config(tmp_path / "config.toml").tts.voice == "estelle"


def test_connected_from_the_browser_then_a_voice_chosen(app, choice, tmp_path):
    window = choice()
    window.second.click()  # « Essayer les voix en ligne »
    assert shown(window) == [texts.ACCOUNT, texts.ACCOUNT_HOW] and window.opened_pages == []
    window.first.click()  # « Se connecter à OpenRouter »
    connection = FakeConnection.made[0]
    assert window.opened_pages == ["https://auth"] and window.page.link.isVisible()
    window.first.click()  # « Rouvrir la page »: the same one
    assert len(FakeConnection.made) == 1 and len(window.opened_pages) == 2
    connection.key, connection.step = "sk-or-1", Step.DONE
    assert until(app, lambda: shown(window) == [texts.ACCOUNT_DONE, texts.VOICES_TRY])
    assert connection.closed
    config = load_config(tmp_path / "config.toml")
    assert resolve_llm_api_key(config.llm) == "sk-or-1"
    assert "sk-or" not in (tmp_path / "config.toml").read_text()
    page = window.page
    assert until(app, lambda: page.left.isVisible()) and "44 sur 50" in page.left.text()
    page.voice.setCurrentIndex(page.voice.findData("openrouter/heygen-bram"))
    assert page.tester.settings()[0].tts.voice == "openrouter/heygen-bram"
    assert window.config.tts.voice == "estelle"  # only heard
    page.tester.finished.emit()
    assert until(app, lambda: len(window.asked) == 2)  # what the voice heard has cost
    window.first.click()  # « Choisir cette voix »
    saved = load_config(tmp_path / "config.toml").tts
    assert (saved.voice, saved.fallback_voice) == ("openrouter/heygen-bram", "estelle")
    assert window.page.key == "mic" and page.tester.closed
    assert window.engine.online is None  # the guide keeps the computer's: free requests are few


def test_connection_refused_then_a_key_typed(app, choice, tmp_path):
    window = choice()
    window.second.click()
    window.first.click()
    connection = FakeConnection.made[0]
    connection.error, connection.step = "Refusé.", Step.FAILED
    assert until(app, lambda: shown(window) == [texts.ACCOUNT_FAILED])
    page = window.page
    assert page.note.isVisible() and page.note.text() == "Refusé." and connection.closed
    window.answers["bad"] = AccountError("Clé refusée.", refused=True)
    page.own_key.setText("bad")
    page.use_key.click()
    assert until(app, lambda: page.note.text() == "Clé refusée.")
    assert not openrouter_ready(window.config)  # not kept
    page.own_key.setText(" sk-or-2 ")
    page.own_key.returnPressed.emit()
    assert until(app, lambda: page.voices_box.isVisible())
    assert resolve_llm_api_key(load_config(tmp_path / "config.toml").llm) == "sk-or-2"
    assert page.own_key.text() == ""


def test_connection_given_up(app, choice):
    window = choice()
    window.second.click()
    window.first.click()
    window.second.click()  # « Garder la voix de l'ordinateur »
    assert window.page.key == "mic" and FakeConnection.made[0].closed


def test_the_guide_speaks_online_when_the_computer_cannot(app, choice):
    window = choice(voice=False)
    window.voiceless = True
    window.set_silent(True)
    store_llm_api_key(window.config.llm, "sk-or-1")
    window.second.click()
    assert until(app, lambda: window.page.voices_box.isVisible())  # the key was there
    window.first.click()
    assert window.page.key == "mic" and not window.narrator.silent
    assert window.engine.online is not None and window.engine.sample_rate == 44_100
    window.go("voice")  # the page of the computer's voice, with it
    assert window.engine.online is None


def test_a_voice_already_chosen_is_not_replaced(app, choice, tmp_path):
    config = Config(language="fr")
    config.tts.voice = "fr-FR-DeniseNeural"
    window = choice(config, again=True)
    assert shown(window) == [texts.CHOICE_OWN] and window.first.text() == "Garder ma voix"
    window.first.click()
    assert window.page.key == "mic" and window.config.tts.voice == "fr-FR-DeniseNeural"


def test_no_online_voice_without_openrouter(app, choice):
    config = Config(language="fr")
    config.llm.api_base_url = "http://localhost:11434/v1"
    window = choice(config)
    assert not window.second.isVisible() and window.page.note.isVisible()


def test_online_voice_of_the_guide_replaced_by_the_computers_when_it_fails():
    engine, online = GuideEngine("fr"), FakeOnline()
    engine.speak_online(online)
    stop = threading.Event()
    assert len(np.concatenate(list(engine.stream(texts.HELLO, stop)))) == 441 and engine.can_say("x")
    online.fails = True
    with pytest.raises(OnlineVoiceError):
        list(engine.stream("Bonjour.", stop))
    engine.live = FakeVoice(seconds=1.0)
    assert sum(len(chunk) for chunk in engine.stream("Bonjour.", stop)) == pytest.approx(44_100, rel=0.01)
