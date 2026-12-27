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

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from orapheo.config import LANGUAGE_VOICES, Config, load_config, save_config
from orapheo.translations import set_language, tr
from orapheo.ui import wizard as ui
from orapheo.wizard import download as download_module
from orapheo.wizard import state as wizard_state
from orapheo.wizard import texts
from orapheo.wizard.download import Download, Progress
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


@pytest.fixture
def opened(app, monkeypatch):
    monkeypatch.setattr(ui, "TICK_MS", 1)
    monkeypatch.setattr(ui, "FOLLOW_MS", 5)
    monkeypatch.setattr(ui, "FIRST_WORDS_MS", 1)
    FakeSpeaker.made, FakeSpeaker.refuses = [], False
    windows = []

    def open_window(config=None, *, reopen=False, **kwargs):
        window = ui.WizardWindow(
            config or Config(language="fr"),
            outputs=lambda: ["Casque", "Écran HDMI"],
            session_to_reopen=lambda: reopen,
            speaker_factory=FakeSpeaker,
            preparation_factory=FakePreparation,
            **kwargs,
        )
        windows.append(window)
        window.show()
        assert until(app, lambda: window.page is not None)
        return window

    yield open_window
    for window in windows:
        window.close()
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
    assert window.page.key == "end" and shown(window) == [texts.THE_END]
    assert wizard_state.load().page == ""  # next time, from the start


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
    assert window.page.key == "end" and window.narrator.silent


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
    assert window.page.key == "end" and window.cut.text() == "Remettre la voix"
    before = len(said(window))
    assert until(app, lambda: window.narrator._next is None)
    assert shown(window) == [texts.THE_END] and len(said(window)) == before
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
