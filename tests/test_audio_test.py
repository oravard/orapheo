"""Microphone and voice tests of the settings window."""

import os
import threading
import time
from typing import ClassVar

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from aivoicecontrol.audio import level  # noqa: E402
from aivoicecontrol.audio.level import LevelMeter  # noqa: E402
from aivoicecontrol.config import Config  # noqa: E402

RATE = 16000
BLOCK = 800  # 50 ms


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def tone(db, n=BLOCK):
    """A block whose level (RMS) is ``db`` dBFS."""
    amplitude = 10 ** (db / 20) * np.sqrt(2)
    return (amplitude * np.sin(np.arange(n) * 2 * np.pi * 440 / RATE)).astype(np.float32)


def feed(meter, clock, db, seconds):
    for _ in range(int(seconds / 0.05)):
        clock.t += 0.05
        meter.feed(tone(db) if db is not None else np.zeros(BLOCK, dtype=np.float32), RATE)


def test_level_meter_verdicts():
    clock = Clock()
    meter = LevelMeter(clock)
    assert meter.read().verdict == level.OPENING
    clock.t += 2.5
    assert meter.read().verdict == level.NO_SIGNAL  # nothing received

    meter.reset()
    feed(meter, clock, None, 2)
    assert meter.read().verdict == level.MUTED  # exact zeros

    meter.reset()
    feed(meter, clock, -60, 2)
    r = meter.read()
    assert r.verdict == level.WAITING and r.noise_db == pytest.approx(-60, abs=0.5) and r.voice_db is None
    feed(meter, clock, -22, 1)
    r = meter.read()
    assert r.verdict == level.GOOD and r.voice_db == pytest.approx(-22, abs=0.5)
    assert r.snr_db == pytest.approx(38, abs=1) and "Bon niveau" in r.message

    meter.reset()
    feed(meter, clock, -65, 2)
    feed(meter, clock, -45, 1)
    assert meter.read().verdict == level.LOW

    meter.reset()
    feed(meter, clock, -40, 3)
    feed(meter, clock, -28, 1.5)  # 12 dB above the room
    r = meter.read()
    assert r.verdict == level.NOISY and "12 dB" in r.message

    clock.t += 0.05
    meter.feed(np.full(BLOCK, 1.0, dtype=np.float32), RATE)
    assert meter.read().verdict == level.CLIPPING

    clock.t += level.CLIP_SHOWN_S + 0.1
    meter.feed(tone(-28), RATE)
    assert meter.read().verdict != level.CLIPPING
    meter.reset()  # a constant offset (USB microphone) is not noise
    for _ in range(40):
        clock.t += 0.05
        meter.feed(tone(-60) - 0.005, RATE)
    assert meter.read().noise_db == pytest.approx(-60, abs=0.5)


class FakeRecorder:
    made: ClassVar[list] = []

    def __init__(self, device=None, **options):
        self.device, self.options = device, options
        self.listener, self.opened, self.closed = None, False, False
        FakeRecorder.made.append(self)

    def set_listener(self, listener):
        self.listener = listener

    def open(self):
        if self.device == "broken":
            from aivoicecontrol.audio.capture import CaptureError

            raise CaptureError("Cannot open microphone broken")
        self.opened = True

    def close(self):
        self.closed = True


@pytest.fixture
def recorders(monkeypatch):
    from aivoicecontrol.audio import capture

    FakeRecorder.made = []
    monkeypatch.setattr(capture, "Recorder", FakeRecorder)
    return FakeRecorder.made


def test_mic_tester(qapp, recorders):
    from aivoicecontrol.ui.audio_test import MicTester

    device, listening, heard = ["USB mic"], [], []
    done = threading.Event()

    def transcribe(audio):
        heard.append(len(audio))
        done.set()
        return "Jason, ouvre le dossier Documents."

    tester = MicTester(lambda: device[0], on_listening=listening.append, transcribe=transcribe)
    assert not tester.record.isEnabled() and not tester.play.isEnabled()
    tester.toggle.click()
    (rec,) = recorders
    assert rec.device == "USB mic" and rec.opened and rec.options["keep_open"] and listening == [True]
    assert tester.toggle.text() == "Arrêter le test"
    rec.listener(tone(-60, 48000), 48000)
    tester._refresh()
    assert tester.status.text().startswith("Parlez normalement")

    tester.record.click()  # a sentence: 1 s at 48 kHz, transcribed at 16 kHz
    for _ in range(4):
        rec.listener(tone(-20, 12000), 48000)
    tester.record.click()
    assert done.wait(5)
    deadline = time.monotonic() + 5  # the answer reaches the window after transcribe() returns
    while tester.heard.text() == "Transcription…" and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert heard == [16000] and tester.sentence_rate == 48000 and tester.play.isEnabled()
    assert tester.heard.text() == "La transcription a compris : « Jason, ouvre le dossier Documents. »"

    device[0] = "Other mic"
    tester.restart()  # another microphone chosen: the test goes on with it
    assert rec.closed and recorders[-1].device == "Other mic" and listening == [True, False, True]
    tester.stop()
    assert recorders[-1].closed and listening[-1] is False and tester.toggle.text() == "Tester le micro"
    assert tester.play.isEnabled()  # the sentence is kept

    device[0] = "broken"
    tester.start()
    assert not tester.running and "impossible à ouvrir" in tester.status.text()
    assert listening[-2:] == [True, False]


class FakeTestSpeaker:
    made: ClassVar[list] = []

    def __init__(self, error=""):
        self.engine = type("E", (), {"label": "fake", "sample_rate": 24000, "load": lambda s: None})()
        self.ready = threading.Event()
        self.error, self.said, self.busy, self.closed = error, [], False, False
        FakeTestSpeaker.made.append(self)

    def start(self):
        self.ready.set()

    def say(self, text):
        self.said.append(text)
        self.busy = True
        return True

    def close(self):
        self.closed = True


def test_voice_tester(qapp, monkeypatch):
    from aivoicecontrol import tts
    from aivoicecontrol.ui.audio_test import VoiceTester

    FakeTestSpeaker.made = []
    asked = []

    def preview(config, key=None):
        asked.append((config.tts.voice, key))
        return FakeTestSpeaker(error="clé refusée" if key == "bad" else "")

    monkeypatch.setattr(tts, "preview_speaker", preview)
    config, key = Config(), [None]
    tester = VoiceTester(lambda: (config, key[0]))
    tester.test()
    tester._follow()  # loaded: the sentence is read
    (speaker,) = FakeTestSpeaker.made
    assert speaker.said[0].startswith("Bonjour, voici ma voix. Il est ")
    assert not tester.button.isEnabled() and tester.status.text() == "Lecture…"
    speaker.busy = False
    tester._follow()
    assert tester.status.text().startswith("✓ Phrase lue") and tester.button.isEnabled()
    tester.test()  # the same voice again: not loaded twice
    assert len(FakeTestSpeaker.made) == 1

    config.tts.voice, key[0] = "fr-FR-DeniseNeural", "bad"
    tester.test()
    tester._follow()
    assert tester.status.text() == "Voix indisponible : clé refusée" and tester.button.isEnabled()
    assert asked[-1] == ("fr-FR-DeniseNeural", "bad")

    config.tts.voice, key[0] = Config().tts.voice, None  # back to the first voice: an error while reading
    tester.test()
    tester._follow()
    speaker.busy = False
    tester._current[1].error = "Azure Speech : quota épuisé"
    tester._follow()
    assert tester.status.text() == "Échec de la lecture : Azure Speech : quota épuisé"
    tester.close_voices()


def test_online_voice_tested_without_the_local_one():
    from aivoicecontrol.tts import preview_speaker
    from aivoicecontrol.tts.azure import AzureEngine

    c = Config()
    c.tts.voice, c.tts.azure_region = "fr-FR-HenriNeural", "francecentral"
    speaker = preview_speaker(c, "typed-key")
    assert isinstance(speaker.engine, AzureEngine) and speaker.engine.key == "typed-key"


def test_settings_window_tests(qapp, recorders):
    from aivoicecontrol.ui.settings import SettingsDialog

    listening = []
    dialog = SettingsDialog(
        Config(), microphones=["Built-in", "USB mic"], on_voice_recording=listening.append
    )
    dialog.microphone.setCurrentIndex(dialog.microphone.findData("Built-in"))
    dialog.mic_test.start()
    assert recorders[-1].device == "Built-in"
    dialog.microphone.setCurrentIndex(dialog.microphone.findData("USB mic"))
    assert recorders[-1].device == "USB mic" and recorders[-2].closed
    dialog.reject()  # closing the window ends the test
    assert recorders[-1].closed and listening[-1] is False
