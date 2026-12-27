"""Answers read aloud: French text made speakable, and the speaker with a fake sound card."""

import sys
import threading
import time
import types
from typing import ClassVar

import numpy as np
import pytest

from orapheo.tts import spoken_answer
from orapheo.tts.fr import number_words, ordinal_words, speakable
from orapheo.tts.speaker import Speaker

# --- numbers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "words"),
    [
        (0, "zéro"),
        (17, "dix-sept"),
        (21, "vingt et un"),
        (71, "soixante et onze"),
        (72, "soixante-douze"),
        (80, "quatre-vingts"),
        (81, "quatre-vingt-un"),
        (91, "quatre-vingt-onze"),
        (200, "deux cents"),
        (201, "deux cent un"),
        (1001, "mille un"),
        (2026, "deux mille vingt-six"),
        (80000, "quatre-vingt mille"),
        (2500000, "deux millions cinq cent mille"),
        (-3, "moins trois"),
    ],
)
def test_number_words(n, words):
    assert number_words(n) == words


def test_feminine_and_ordinals():
    assert number_words(21, feminine=True) == "vingt et une"
    assert number_words(1, feminine=True) == "une"
    assert [ordinal_words(n) for n in (1, 2, 5, 9, 21, 80)] == [
        "premier",
        "deuxième",
        "cinquième",
        "neuvième",
        "vingt et unième",
        "quatre-vingtième",
    ]


# --- answers made speakable ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        (
            "Il te reste 52 Go libres ; le dossier occupe 12,4 Go.",
            "Il te reste cinquante-deux gigaoctets libres; "
            "le dossier occupe douze virgule quatre gigaoctets.",
        ),
        ("1,5 Go et 1 min 30 s", "un virgule cinq gigaoctet et une minute trente secondes"),
        (
            "à 18 h 30, 14h05, 9:15 ou 21 h",
            "à dix-huit heures trente, quatorze heures cinq, neuf heures quinze ou vingt et une heures",
        ),
        ("il fait -3 °C, CPU à 23 %", "il fait moins trois degrés, cé pé u à vingt-trois pour cent"),
        (
            "le 2026-12-01, le 1er et le 2e",
            "le premier décembre deux mille vingt-six, le premier et le deuxième",
        ),
        (
            "3 600 000 fichiers, entre 10-12 min",
            "trois millions six cent mille fichiers, entre dix et douze minutes",
        ),
        ("192.168.1.20.", "cent quatre-vingt-douze point cent soixante-huit point un point vingt."),
        ("Version 3.5, port 8080", "Version trois point cinq, port huit mille quatre-vingts"),
        ("~/Documents/lettre-mairie.doc", "lettre-mairie point doc, dans Documents"),
        ("rapport.pdf et notes.txt.", "rapport point pé dé èf et notes point té ixe té."),
        ("le service sshd ✓", "le service èss èss ache dé"),
        ("voir https://www.meteo.fr/lyon/demain", "voir meteo point èf èr"),
        ("C'est fait.", "C'est fait."),
        (  # typographic hyphen copied by the model, lone extension, abbreviated month
            "le fichier .doc ~/Documents/lettre\u2011mairie.doc du 2 déc. à 9 h",
            "le fichier point doc lettre-mairie point doc, dans Documents du deux décembre à neuf heures",
        ),
        (
            "52 Go libres sur / (95 %) ; ok",
            "cinquante-deux gigaoctets libres sur la racine, quatre-vingt-quinze pour cent, ok",
        ),
        ("sshd.service, Livebox-5G", "èss èss ache dé point service, Livebox-cinq gé"),
    ],
)
def test_speakable(text, spoken):
    assert speakable(text) == spoken


def test_spoken_answer():
    assert spoken_answer("C'est **fait** : `~/a.txt`") == "C'est fait : ~/a.txt"
    assert spoken_answer("", "HTTP 429") == "Désolé, la commande n'a pas abouti."
    assert spoken_answer("", "") == ""


# --- speaker -------------------------------------------------------------------------------------


class FakeOutput:
    """Sound card pulling 10 ms blocks every 2 ms; records what it played."""

    played: ClassVar[list] = []
    opened: ClassVar[list] = []

    def __init__(self, samplerate, callback, **kw):
        self.samplerate, self.callback, self.running = samplerate, callback, False
        self.closed = False
        FakeOutput.opened.append(self)

    def start(self):
        self.running = True
        threading.Thread(target=self._pull, daemon=True).start()

    def _pull(self):
        while self.running:
            out = np.zeros((240, 1), dtype=np.float32)
            self.callback(out, 240, None, None)
            FakeOutput.played.append(out[:, 0].copy())
            time.sleep(0.002)

    def stop(self):
        self.running = False

    abort = stop

    def close(self):
        self.running, self.closed = False, True


class FakeEngine:
    label = "fake"
    sample_rate = 24000

    def __init__(self, chunks=5, delay=0.0):
        self.chunks, self.delay = chunks, delay
        self.texts = []

    def load(self):
        pass

    def stream(self, text, stop):
        self.texts.append(text)
        for _ in range(self.chunks):
            if stop.is_set():
                return
            time.sleep(self.delay)
            yield np.full(480, 0.5, dtype=np.float32)


@pytest.fixture
def card(monkeypatch):
    FakeOutput.played, FakeOutput.opened = [], []
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=FakeOutput))
    return FakeOutput


def wait_for(condition, timeout=3):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    return condition()


def test_answer_is_played_after_a_short_silence(card):
    engine = FakeEngine()
    speaker = Speaker(engine, prepare=str.upper)
    speaker.start()
    speaker.say("bonjour")
    assert wait_for(lambda: sum(int((b == 0.5).sum()) for b in card.played) == 5 * 480)
    audio = np.concatenate(card.played)
    first = int(np.argmax(audio == 0.5))
    assert first >= 12000  # 0.5 s of silence first: the sound card may be waking up
    assert engine.texts == ["BONJOUR"]
    speaker.close()


def test_output_woken_up_before_the_answer(card):
    """A request is being said: the output opens at once (silence), the answer then plays on
    it, awake, after a short lead; it stays open, then closes once quiet."""
    from orapheo.tts import speaker as module

    now = [100.0]
    engine = FakeEngine()
    speaker = Speaker(engine, clock=lambda: now[0])
    speaker.start()
    speaker.wake_output()
    assert wait_for(lambda: speaker._output is not None) and card.opened[0].running
    now[0] += 2  # the model thinks
    speaker.say("voilà")
    assert wait_for(lambda: sum(int((b == 0.5).sum()) for b in card.played) == 5 * 480)
    first = int(np.argmax(np.concatenate(card.played) == 0.5))
    assert 2400 <= first < 12000  # 0.1 s: already awake
    assert len(card.opened) == 1  # the same output
    time.sleep(0.6)
    assert not card.opened[0].closed  # kept open for a follow-up
    now[0] += module.WAKE_HOLD_S + module.QUIET_HOLD_S
    assert wait_for(lambda: card.opened[0].closed)
    speaker.say("encore")  # opened again when needed
    assert wait_for(lambda: len(card.opened) == 2)
    speaker.close()
    assert card.opened[1].closed


class FrozenOutput(FakeOutput):
    """Open, but never pulls audio: the stream kept across a suspend (PipeWire-JACK)."""

    def start(self):
        self.running = True


def test_output_frozen_after_a_suspend_is_opened_again(card, monkeypatch):
    """The reading went on over a suspend: the output, never pulled again, is opened again and
    the answer plays; the reading ends (hands-free listening no longer deaf)."""
    from orapheo.tts import speaker as module

    monkeypatch.setattr(module, "STALL_S", 0.2)
    streams = iter([FrozenOutput, FakeOutput])
    monkeypatch.setitem(
        sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=lambda **kw: next(streams)(**kw))
    )
    speaker = Speaker(FakeEngine())
    speaker.start()
    speaker.say("L'ordinateur se met en veille.")
    assert wait_for(lambda: sum(int((b == 0.5).sum()) for b in card.played) == 5 * 480)
    assert len(card.opened) == 2 and wait_for(lambda: card.opened[0].closed)
    assert wait_for(lambda: not speaker.busy)
    speaker.close()


def test_output_still_frozen_abandons_the_reading(card, monkeypatch):
    from orapheo.tts import speaker as module

    monkeypatch.setattr(module, "STALL_S", 0.2)
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=FrozenOutput))
    speaker = Speaker(FakeEngine())
    speaker.start()
    speaker.say("bonjour")
    assert wait_for(lambda: len(card.opened) == 2)
    assert wait_for(lambda: speaker._pending == 0 and not speaker.busy)
    speaker.say("encore")  # the next answer tries again
    assert wait_for(lambda: len(card.opened) == 3)
    speaker.close()


def test_output_chosen_by_name_that_takes_its_own_rate_only(card, monkeypatch):
    """PipeWire's JACK outputs take 48 kHz only: opened so, the voice brought to it."""

    def output(samplerate, **kw):
        if samplerate != 48000:
            raise OSError("Invalid sample rate")
        return FakeOutput(samplerate, **kw)

    fake = types.SimpleNamespace(
        OutputStream=output, query_devices=lambda *a: {"name": "Casque", "default_samplerate": 48000.0}
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    speaker = Speaker(FakeEngine(), output_device="Casque")
    speaker.start()
    speaker.say("bonjour")
    assert wait_for(lambda: sum(int((b > 0.4).sum()) for b in card.played) > 4700)  # twice the samples
    assert wait_for(lambda: not speaker.busy)
    assert card.opened[0].samplerate == 48000 and speaker.failure == ""
    speaker.say("encore")
    assert wait_for(lambda: len(speaker.engine.texts) == 2)
    assert len(card.opened) == 1  # the same output, not opened again for its rate
    speaker.close()


def test_output_that_refuses_everything_is_told(monkeypatch):
    def broken(**kw):
        raise OSError("no audio device")

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=broken))
    speaker = Speaker(FakeEngine())
    speaker.start()
    speaker.say("bonjour")
    assert wait_for(lambda: speaker.failure == "no audio device")
    speaker.close()


def test_wake_output_failure_is_harmless(monkeypatch):
    import types

    def broken(**kw):
        raise OSError("no audio device")

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(OutputStream=broken))
    speaker = Speaker(FakeEngine())
    speaker.wake_output()
    time.sleep(0.05)
    assert speaker._output is None


def test_key_press_interrupts_and_reports_the_echo(card):
    engine = FakeEngine(chunks=200, delay=0.005)  # about a second of synthesis
    speaker = Speaker(engine)
    speaker.start()
    speaker.say("une longue réponse")
    assert wait_for(lambda: speaker.speaking)
    assert speaker.stop() is True  # was sounding: the microphone heard it
    assert wait_for(lambda: not speaker.speaking)
    time.sleep(0.05)
    count = len(card.played)
    time.sleep(0.05)
    assert not any((b != 0).any() for b in card.played[count:])  # silence only
    assert speaker.stop() is False or not speaker.speaking
    speaker.close()


def test_new_answer_replaces_the_current_one(card):
    engine = FakeEngine(chunks=100, delay=0.005)
    speaker = Speaker(engine)
    speaker.start()
    speaker.say("première")
    assert wait_for(lambda: engine.texts == ["première"])
    speaker.say("seconde")
    assert wait_for(lambda: engine.texts == ["première", "seconde"])
    speaker.close()


def test_engine_failure_is_kept():
    class Broken(FakeEngine):
        def load(self):
            raise RuntimeError("lecture à voix haute non installée")

    speaker = Speaker(Broken())
    speaker.start()
    assert speaker.ready.wait(2) and "non installée" in speaker.error
    speaker.say("rien")  # ignored without error
    speaker.close()


def test_nvblas_is_never_preloaded(tmp_path, monkeypatch):
    """NVBLAS loaded globally takes over PyTorch's BLAS: the voice then fails after Whisper."""
    import importlib.util

    from orapheo.stt import cuda_libs

    lib = tmp_path / "nvidia" / "cublas" / "lib"
    lib.mkdir(parents=True)
    for name in ("libcublas.so.12", "libcublasLt.so.12", "libnvblas.so.12"):
        (lib / name).touch()
    spec = types.SimpleNamespace(submodule_search_locations=[str(tmp_path / "nvidia")])
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: spec)
    assert [p.name for p in cuda_libs._nvidia_lib_files()] == ["libcublas.so.12", "libcublasLt.so.12"]


def test_answer_follows_the_waiting_sentence(card):
    engine = FakeEngine(chunks=40, delay=0.005)
    speaker = Speaker(engine)
    speaker.start()
    assert speaker.ready.wait(2)
    assert speaker.say("Voyons voir…", filler=True)
    assert wait_for(lambda: engine.texts == ["Voyons voir…"])
    assert not speaker.say("Un instant…", filler=True)  # never two at once
    speaker.say("La réponse.")  # not cut: said after the few waiting words
    assert wait_for(lambda: engine.texts == ["Voyons voir…", "La réponse."])
    assert sum(int((b == 0.5).sum()) for b in card.played) >= 40 * 480  # the filler played in full
    assert wait_for(lambda: not speaker.speaking and speaker._pending == 0)
    speaker.say("Une longue réponse.")
    assert wait_for(lambda: len(engine.texts) == 3)
    assert not speaker.say("Alors…", filler=True)  # an answer is being read
    speaker.close()


def test_waiting_sentences_change():
    import random

    from orapheo.tts import FILLERS, filler

    rng = random.Random(1)
    previous = ""
    for _ in range(30):
        sentence = filler("fr", previous, rng)
        assert sentence in FILLERS["fr"] and sentence != previous
        previous = sentence
    assert filler("de") in FILLERS["en"]


def test_speaker_busy_while_reading_and_its_echo():
    from orapheo.tts.speaker import ECHO_WINDOW_S, Speaker

    now = [100.0]
    speaker = Speaker(object(), clock=lambda: now[0])
    assert not speaker.busy
    speaker._pending = 1  # an answer to read
    assert speaker.busy
    speaker._pending, speaker._last_sound = 0, now[0]
    assert speaker.busy  # its echo may still be in the microphone
    now[0] += ECHO_WINDOW_S + 0.1
    assert not speaker.busy
    speaker._pending, speaker.error = 1, "no voice"
    assert not speaker.busy  # never loaded: nothing will be read


def test_echo_window_counts_the_output_latency():
    from orapheo.tts.speaker import ECHO_WINDOW_S, Speaker

    now = [100.0]
    speaker = Speaker(object(), clock=lambda: now[0])
    speaker._latency, speaker._last_sound = 0.2, now[0]
    now[0] += ECHO_WINDOW_S + 0.1
    assert speaker.busy  # still being played by the sound card
    now[0] += 0.2
    assert not speaker.busy


class SilentEndEngine(FakeEngine):
    """Like the online voice: silence in the middle (kept) and about 1 s at the end."""

    def stream(self, text, stop):
        self.texts.append(text)
        yield np.zeros(2400, dtype=np.float32)  # before the speech
        yield np.full(480, 0.5, dtype=np.float32)
        yield np.concatenate([np.zeros(4800, dtype=np.float32), np.full(480, 0.5, dtype=np.float32)])
        yield np.concatenate([np.full(240, 0.5, dtype=np.float32), np.full(2400, 1e-4, dtype=np.float32)])
        for _ in range(8):
            yield np.zeros(2400, dtype=np.float32)


def test_silence_at_the_end_is_not_played(card):
    """The microphone listens again as soon as the voice is over: a « oui » said right after a
    question is heard (the voice's final silence kept it deaf)."""
    from orapheo.tts.speaker import TAIL_KEPT_S

    speaker = Speaker(SilentEndEngine())
    speaker.start()
    assert speaker.ready.wait(2)
    speaker.say("Je peux continuer ?")
    assert wait_for(lambda: speaker._pending == 0 and not speaker._buffered())
    played = np.concatenate(card.played)
    loud = np.flatnonzero(played == 0.5)
    assert len(loud) == 480 + 480 + 240  # all the speech
    assert loud[-1] - loud[0] + 1 == 480 + 4800 + 480 + 240  # the pause in the middle kept
    tail = played[loud[-1] + 1 :]
    assert int((tail == np.float32(1e-4)).sum()) == int(TAIL_KEPT_S * 24000)  # only a little after
    speaker.close()


def test_wake_up_tone_until_the_answer(card):
    """A faint low tone from the request on (speakers falling asleep without signal), then the
    speech right after it; the tone is no echo for the microphone."""
    engine = FakeEngine()
    speaker = Speaker(engine, wake_signal=(40.0, -40.0))
    speaker.start()
    speaker.wake_output()
    assert wait_for(lambda: speaker._output is not None and len(card.played) > 20)
    tone = np.concatenate(card.played)
    assert 0.005 < np.abs(tone).max() <= 0.0101  # -40 dBFS
    assert abs(tone[0]) < 0.001  # faded in: no click
    assert not speaker.busy and not speaker.speaking  # hands-free listening goes on
    time.sleep(1.0)  # awake
    speaker.say("voilà")
    assert wait_for(lambda: sum(int((b == 0.5).sum()) for b in card.played) == 5 * 480)
    audio = np.concatenate(card.played)
    first = int(np.argmax(audio == 0.5))
    assert first > 240 and np.abs(audio[first - 240 : first]).max() > 0.005  # tone, then speech
    time.sleep(0.05)
    count = len(card.played)
    time.sleep(0.05)
    assert not any((b != 0).any() for b in card.played[count:])  # the tone is over
    speaker.close()


def test_wake_up_tone_stops_at_a_key_press_and_after_a_while(card):
    now = [100.0]
    speaker = Speaker(FakeEngine(), wake_signal=(40.0, -40.0), clock=lambda: now[0])
    speaker.wake_output()
    assert speaker._clock() < speaker._signal_until
    speaker.stop()  # a key: the user speaks
    assert speaker._clock() >= speaker._signal_until
    speaker.wake_output()
    now[0] += 16  # no answer
    assert speaker._clock() >= speaker._signal_until
    speaker.close()


def test_no_tone_by_configuration():
    from orapheo.config import Config
    from orapheo.tts import wake_signal

    config = Config()
    assert wake_signal(config) == (40.0, -40.0)
    config.tts.wake_signal_db = 0
    assert wake_signal(config) is None


def test_ellipsis_spoken_as_three_dots():
    """Pocket TTS knows « ... », not « … » (spike: random intonation of « Voyons voir… »)."""
    from orapheo.tts.pocket import voice_text

    assert voice_text("Voyons voir…") == "Voyons voir..."
    assert voice_text("Un instant") == "Un instant"
