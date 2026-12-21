"""Commands without the name (wake/bare.py): short utterances said alone, observed only."""

import json

import numpy as np
import pytest

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.i18n import get_rules
from orapheo.wake import trace as t
from orapheo.wake.bare import IsolatedUtterance, bare_command
from orapheo.wake.listener import WakeEvent, WakeListener, WakeOptions
from orapheo.wake.vad import FRAME


def speech(seconds):
    return np.ones(int(seconds * SAMPLE_RATE), dtype=np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


# --- the words ------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Plus bas.", "plus bas", "Plus bas !", " PLUS BAS…"])
def test_the_command_alone(text):
    assert bare_command(text, get_rules("fr").bare_commands).keys == "pagedown"


@pytest.mark.parametrize("text", ["Plus bas, voilà.", "Un peu plus bas.", "", "Merci.", "Plus"])
def test_not_the_command_alone(text):
    assert bare_command(text, get_rules("fr").bare_commands) is None


def test_english_commands():
    commands = get_rules("en").bare_commands
    assert bare_command("Scroll up.", commands).keys == "pageup"
    assert bare_command("Scroll down", commands).keys == "pagedown"


# --- an utterance said alone ---------------------------------------------------------------------


def run(parts, state="standby"):
    """The utterances found, as their lengths (seconds)."""
    isolated, found = IsolatedUtterance(), []
    for part in parts:
        audio = np.asarray(part, dtype=np.float32)
        for frame in audio[: len(audio) // FRAME * FRAME].reshape(-1, FRAME):
            out = isolated.push(frame, bool(frame.any()), state)
            if out is not None:
                found.append((len(out) / SAMPLE_RATE, isolated.speech_s))
    return found


def test_short_words_with_silence_around():
    ((length, spoken),) = run([silence(1), speech(0.6), silence(1)])
    assert spoken == pytest.approx(0.6, abs=0.04)
    assert length == pytest.approx(0.3 + 0.6 + 0.6, abs=0.07)  # syllable before, silence after


def test_a_short_gap_inside_the_words_is_kept():
    """« plus … bas »: a gap shorter than the silence needed after is part of the utterance."""
    ((_, spoken),) = run([silence(1), speech(0.3), silence(0.2), speech(0.3), silence(1)])
    assert spoken == pytest.approx(0.8, abs=0.05)


@pytest.mark.parametrize(
    "parts",
    [
        [silence(1), speech(2), silence(1)],  # too long: a sentence
        [silence(1), speech(0.06), silence(1)],  # too short: a click
        [silence(0.3), speech(0.6), silence(1)],  # no silence before
        [silence(1), speech(0.6), silence(0.4), speech(1), silence(1)],  # no silence after
        [silence(1), speech(1.5), silence(0.3), speech(0.5), silence(1)],  # the end of a sentence
    ],
)
def test_not_said_alone(parts):
    assert run(parts) == []


def test_only_when_listened_to():
    assert run([silence(1), speech(0.6), silence(1)], state=None) == []


# --- in the listening ------------------------------------------------------------------------------


class Harness:
    def __init__(self, tmp_path, answers, *, names=(), text=False, **options):
        self.answers = list(answers)
        self.names = list(names)
        self.heard = []
        self.events = []
        self.trace = t.WakeTrace(tmp_path / "wake.jsonl", text=text, sound_dir=tmp_path / "sounds")

        def bare(audio):
            self.heard.append(len(audio) / SAMPLE_RATE)
            bare.details = {"words": 2, "avg_logprob": -0.2, "no_speech_prob": 0.01}
            return self.answers.pop(0)

        self.listener = WakeListener(
            "Jason",
            lambda audio: self.names.pop(0) if self.names else "",
            lambda event, audio: self.events.append(event),
            vad=lambda frames: (np.abs(frames).max(axis=1) > 0.5).astype(np.float32),
            options=WakeOptions(**options),
            trace=self.trace,
            bare=bare,
            bare_commands=get_rules("fr").bare_commands,
        )

    def feed(self, *parts):
        for part in parts:
            self.listener.feed(part)

    def lines(self, kind):
        try:
            records = [json.loads(x) for x in self.trace.path.read_text().splitlines()]
        except FileNotFoundError:
            return []
        return [r for r in records if r["kind"] == kind]


def test_observed_in_standby_without_text_nor_sound(tmp_path):
    h = Harness(tmp_path, ["Plus bas."])
    h.feed(silence(1), speech(0.6), silence(1.5))
    assert h.events == []  # observed only: nothing done
    (line,) = h.lines("bare")
    assert line["command"] == "pagedown" and line["state"] == "standby"
    assert line["speech_s"] == pytest.approx(0.6, abs=0.04) and line["avg_logprob"] == -0.2
    assert "heard" not in line and "sound" not in line


def test_other_short_words_are_noted_without_command(tmp_path):
    h = Harness(tmp_path, ["Bonjour."], text=True)
    h.feed(silence(1), speech(0.6), silence(1.5))
    (line,) = h.lines("bare")
    assert line["command"] is None and line["heard"] == "Bonjour."
    assert (tmp_path / "sounds").exists() and line["sound"].endswith("-bare.wav")


def test_a_sentence_is_not_transcribed_for_it(tmp_path):
    h = Harness(tmp_path, [])
    h.feed(silence(1), speech(2.5), silence(1.5))
    assert h.heard == [] and h.lines("bare") == []


def test_observed_in_the_follow_up(tmp_path):
    h = Harness(tmp_path, ["Plus haut."])
    h.feed(silence(1))
    h.listener.follow_up()
    h.feed(silence(0.7), speech(0.6), silence(2))
    (line,) = h.lines("bare")
    assert line["command"] == "pageup" and line["state"] == "follow_up"
    assert h.events[0] is WakeEvent.FOLLOW_UP and WakeEvent.WAKE in h.events  # (a request, still)


def test_not_while_an_answer_is_awaited(tmp_path):
    h = Harness(tmp_path, [])
    answers = []
    h.feed(silence(1))
    h.listener.expect_answer(answers.append, 5.0)
    h.feed(silence(0.7), speech(0.5), silence(1.5))
    assert h.heard == [] and len(answers) == 1


def test_not_inside_a_request_after_the_name(tmp_path):
    h = Harness(tmp_path, [], names=["Jason, ouvre le navigateur."])
    h.feed(silence(1), speech(1.5), silence(0.7), speech(0.5), silence(2))
    assert h.heard == []


def test_statistics():
    records = [
        {"time": "2026-12-21T08:00:00.000", "kind": "listen", "audio_s": 3600.0, "busy_s": 0.0,
         "capture_s": 0.0, "speech_s": 600.0, "compare_s": 0.0, "follow_ups": 0, "floor_db": -60.0},
        {"time": "2026-12-21T08:10:00.000", "kind": "bare", "id": "r-1", "command": "pagedown",
         "state": "standby", "speech_s": 0.6, "level_db": -30.0, "floor_db": -60.0, "avg_logprob": -0.2},
        {"time": "2026-12-21T08:11:00.000", "kind": "bare", "id": "r-2", "command": None,
         "state": "standby", "speech_s": 0.5, "avg_logprob": -0.8},
    ]  # fmt: skip
    text = "\n".join(t.wake_stats(records))
    assert "Commandes sans prénom (observation) : 2 énoncés courts isolés transcrits" in text
    assert "reconnus comme commande 1 (1.0 par heure)" in text
    assert "pagedown 1 ; en veille 1" in text
