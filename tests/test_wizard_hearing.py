"""The guide listens and writes: the microphone's verdict, the end of a sentence, the model chosen,
prepared, and replaced when the card cannot hold it (wizard/ear.py, wizard/hearing.py)."""

import types

import numpy as np
import pytest

from orapheo.audio import level
from orapheo.audio.devices import likely_microphones
from orapheo.audio.level import Reading
from orapheo.stt.speed import Speed, TooBig
from orapheo.wizard import hearing
from orapheo.wizard.ear import DEAD_S, NOTHING_S, Ear, MicCheck, Sentence
from orapheo.wizard.hearing import LARGE, SMALL, Choice, HearingPreparation
from orapheo.wizard.voice import Stage


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def reading(verdict, level_db=-60.0, noise=-60.0, voice=None):
    return Reading(level_db, -20.0, noise, voice, verdict, verdict)


def verdict_of(steps, step_s=0.1):
    """The verdict after ``steps`` [(reading, seconds)…], and when it came."""
    clock = Clock()
    check, spent = MicCheck(clock), 0.0
    for shown, seconds in steps:
        for _ in range(round(seconds / step_s)):
            clock.now += step_s
            spent += step_s
            if (found := check.read(shown)) is not None:
                return found, round(spent, 1)
    return None, round(spent, 1)


SILENCE = reading(level.WAITING)
TALK = reading(level.GOOD, level_db=-25, voice=-25)
PAUSE = reading(level.GOOD, level_db=-58, voice=-25)


def test_verdict_at_the_first_pause_of_a_few_words():
    found, at = verdict_of([(SILENCE, 2), (TALK, 3), (PAUSE, 5)])
    assert found == level.GOOD and 5.5 <= at <= 6.2  # not in the middle of the words
    found, at = verdict_of([(SILENCE, 1), (TALK, 20)])  # who never stops is not listened to for ever
    assert found == level.GOOD and at < 8


def test_first_words_seen_as_faint_then_well_heard():
    low = reading(level.LOW, level_db=-42, voice=-42)
    assert verdict_of([(low, 0.5), (TALK, 2), (PAUSE, 2)])[0] == level.GOOD
    assert verdict_of([(low, 3), (reading(level.LOW, voice=-42), 2)])[0] == level.LOW


def test_saturation_is_kept_though_it_is_brief():
    loud = reading(level.CLIPPING, level_db=-3, voice=-3)
    assert verdict_of([(loud, 0.5), (TALK, 2), (PAUSE, 2)])[0] == level.CLIPPING


def test_nobody_heard_and_dead_microphone():
    found, at = verdict_of([(SILENCE, 30)])
    assert found == level.WAITING and at == pytest.approx(NOTHING_S, abs=0.2)
    muted = reading(level.MUTED, level_db=-90)
    found, at = verdict_of([(muted, 30)])
    assert found == level.MUTED and at == pytest.approx(DEAD_S, abs=0.2)
    assert verdict_of([(muted, DEAD_S / 2), (SILENCE, 1)])[0] is None  # it only woke up slowly


class FakeRecorder:
    def __init__(self):
        self.opened, self.listener = False, None

    def set_listener(self, listener):
        self.listener = listener

    def open(self):
        self.opened = True

    def close(self):
        self.opened = False


def test_ear_keeps_the_last_seconds_and_gives_each_block_once():
    recorder = FakeRecorder()
    ear = Ear("Casque", lambda device: recorder)
    ear.start()
    for i in range(40):
        recorder.listener(np.full(16_000, i / 100, dtype=np.float32), 16_000)
    assert len(ear.take()) == 40 and ear.take() == []
    audio, rate = ear.last(2.5)
    assert rate == 16_000 and len(audio) == 40_000 and audio[-1] == pytest.approx(0.39)
    assert len(ear.last(100)[0]) == 30 * 16_000
    ear.stop()
    assert not recorder.opened and recorder.listener is None


def test_sentence_is_over_after_a_silence():
    sentence = Sentence(vad=lambda frames: np.abs(frames.reshape(-1, 512)).max(axis=1))

    def say(value, seconds, rate=48_000):
        for _ in range(round(seconds * 20)):
            sentence.feed(np.full(rate // 20, value, dtype=np.float32), rate)

    say(0.0, 5)
    assert not sentence.spoken and not sentence.over
    say(0.9, 1)
    say(0.0, 0.8)  # a pause inside it
    assert sentence.spoken and not sentence.over
    say(0.9, 0.5)
    assert not sentence.over
    say(0.0, 1.6)
    assert sentence.over
    assert len(sentence.audio) == pytest.approx(8.9 * 16_000, rel=0.01)


def test_outputs_are_not_microphones(monkeypatch):
    names = ["Micro USB", "Haut-parleurs", "speech-dispatcher-dummy"]
    monkeypatch.setattr("orapheo.audio.devices.microphone_names", lambda: names)
    monkeypatch.setattr("orapheo.audio.devices.output_names", lambda: ["Haut-parleurs"])
    assert likely_microphones() == ["Micro USB"]
    names[:] = ["Haut-parleurs"]  # one name for a headset's two sides: better than nothing
    assert likely_microphones() == ["Haut-parleurs"]


# --- the model -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("float16", "memory", "model"),
    [(True, 8.6, LARGE), (True, 4.3, LARGE), (True, 2.1, SMALL), (True, None, LARGE), (False, 8.6, SMALL)],
)
def test_model_for_this_computer(monkeypatch, float16, memory, model):
    monkeypatch.setattr("orapheo.stt.local.computes_float16", lambda: float16)
    monkeypatch.setattr("orapheo.stt.gpu_state.gpu_memory_gb", lambda: memory)
    assert hearing.choose() == Choice(model, "auto")


def test_files_of_a_model_the_big_one_last(monkeypatch):
    names = [".gitattributes", "README.md", "config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
    monkeypatch.setattr(hearing.stt_speed, "is_downloaded", lambda model: False)
    monkeypatch.setattr("huggingface_hub.HfApi.list_repo_files", lambda self, repository: names)
    files = hearing.whisper_files(SMALL)
    assert [name for _, name, _ in files] == ["config.json", "tokenizer.json", "vocabulary.txt", "model.bin"]
    assert {repository for repository, _, _ in files} == {"Systran/faster-whisper-small"}
    monkeypatch.setattr(hearing.stt_speed, "is_downloaded", lambda model: True)
    assert hearing.whisper_files(SMALL) == []  # nothing asked to the network


class FakeEngine:
    def __init__(self, choice):
        self.choice, self.closed = choice, False

    def transcribe(self, audio, language):
        return f"{self.choice.model} {language}"

    def close(self):
        self.closed = True


def prepared(fits, seconds=0.4, chosen=LARGE, download_error=None):
    """A preparation that has run: ``fits(choice)`` tells whether the model loads."""
    downloads = []

    def load_and_time(engine):
        if not fits(engine.choice):
            raise TooBig("CUDA failed with error out of memory")
        return Speed(seconds, 5.0, engine.choice.device != "cpu")

    def download(model):
        def run():
            downloads.append(model)
            if download_error:
                raise download_error

        return types.SimpleNamespace(run=run, progress=lambda: hearing.Progress(1, 2))

    preparation = HearingPreparation(
        choose=lambda: Choice(chosen),
        engine_factory=FakeEngine,
        load_and_time=load_and_time,
        download_factory=download,
    )
    preparation.start()
    preparation._thread.join(5)
    return preparation, downloads


def test_model_downloaded_loaded_and_used():
    preparation, downloads = prepared(lambda choice: True)
    assert preparation.stage is Stage.READY and downloads == [LARGE]
    assert preparation.transcribe(np.zeros(10), "en")[0] == f"{LARGE} en"
    engine = preparation.engine
    preparation.close()
    assert engine.closed


def test_a_full_card_gets_a_lighter_model():
    preparation, downloads = prepared(lambda choice: choice.model == SMALL)
    assert preparation.stage is Stage.READY and preparation.choice == Choice(SMALL)
    assert downloads == [LARGE, SMALL] and not preparation.can_improve  # already tried
    preparation, _ = prepared(lambda choice: choice.device == "cpu")
    assert preparation.choice == Choice(SMALL, "cpu")
    preparation, _ = prepared(lambda choice: False)
    assert preparation.stage is Stage.FAILED and isinstance(preparation.error, TooBig)


def test_a_failed_download_is_no_reason_for_another_model():
    preparation, downloads = prepared(lambda choice: True, download_error=OSError("no network"))
    assert preparation.stage is Stage.FAILED and downloads == [LARGE]


def test_a_more_accurate_model_only_where_it_can_be_quick():
    preparation, downloads = prepared(lambda choice: True, seconds=0.3, chosen=SMALL)
    assert preparation.can_improve
    old = preparation.engine
    preparation.improve()
    preparation._thread.join(5)
    assert old.closed and preparation.choice == Choice(LARGE) and downloads == [SMALL, LARGE]
    assert not preparation.can_improve
    slow, _ = prepared(lambda choice: True, seconds=3.0, chosen=SMALL)
    assert not slow.can_improve
