"""Commands without the name (wake/bare.py): short utterances said alone, observed only."""

import json

import numpy as np
import pytest

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.i18n import get_rules
from orapheo.wake import trace as t
from orapheo.wake.bare import (
    EarlyTranscription,
    IsolatedUtterance,
    bare_command,
    user_commands,
    without_repeats,
)
from orapheo.wake.bare_voice import KEPT, CommandVoice
from orapheo.wake.listener import WakeEvent, WakeListener, WakeOptions
from orapheo.wake.vad import FRAME
from orapheo.wake.voice import Alert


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


class FakeMatcher:
    """The comparison with the user's takes, alerting at the given audio times (seconds): (time
    of the name's end, its length)."""

    def __init__(self, alerts):
        self.alerts, self.received = list(alerts), 0

    def reset(self):
        pass

    def background(self, audio):
        return []

    def push(self, audio, *, active=True):
        self.received += len(audio)
        now, out = self.received / SAMPLE_RATE, []
        while self.alerts and self.alerts[0][0] <= now:
            end, length = self.alerts.pop(0)
            out.append(Alert(0.31, now - end + length, now - end, "far", 3))
        return out


class Harness:
    def __init__(
        self, tmp_path, answers, *, names=(), text=False, alerts=None, confirms=(), act=False,
        judge=None, voice=None, early=None, **options,
    ):  # fmt: skip
        self.answers = list(answers)
        self.done = []
        self.confirms = list(confirms)
        self.names = list(names)
        self.heard = []
        self.events = []
        self.trace = t.WakeTrace(tmp_path / "wake.jsonl", text=text, sound_dir=tmp_path / "sounds")

        def bare(audio, wanted):
            self.heard.append(len(audio) / SAMPLE_RATE)
            self.wanted = wanted
            bare.details = {"words": 2, "avg_logprob": -0.2, "no_speech_prob": 0.01}
            return self.answers.pop(0)

        self.listener = WakeListener(
            "Jason",
            lambda audio: self.names.pop(0) if self.names else "",
            lambda event, audio: self.events.append(event),
            vad=lambda frames: (np.abs(frames).max(axis=1) > 0.5).astype(np.float32),
            options=WakeOptions(**options),
            trace=self.trace,
            voice=FakeMatcher(alerts) if alerts is not None else None,
            confirm=(lambda audio, at: self.confirms.pop(0)) if alerts is not None else None,
            bare=bare,
            bare_commands=get_rules("fr").bare_commands,
            on_bare=(lambda command: self.done.append(command.keys)) if act else None,
            judge=judge,
            bare_voice=voice,
            early=early or EarlyTranscription(run=lambda work: work()),  # (written at once)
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


def test_taken_for_the_name_then_refused(tmp_path):
    """Seen on the laptop: « plus bas » alerted as « Jason » (score 0.29 to 0.34); Whisper does
    not hear the name, so the utterance is looked at as a command without the name."""
    h = Harness(tmp_path, ["Plus bas."], alerts=[(1.6, 0.5)], confirms=[None])
    h.feed(silence(1), speech(0.6), silence(2))
    assert h.events == []
    (alert,) = h.lines("alert")
    (line,) = h.lines("bare")
    assert not alert["confirmed"] and line["command"] == "pagedown" and line["state"] == "standby"
    assert line["speech_s"] == pytest.approx(0.6, abs=0.04)


def test_not_looked_at_when_the_name_is_heard(tmp_path):
    h = Harness(tmp_path, [], alerts=[(1.6, 0.5)], confirms=[""])
    h.feed(silence(1), speech(0.6), silence(2))
    assert h.heard == [] and h.lines("bare") == []
    assert WakeEvent.WAKE in h.events


# --- done (bare_commands = "on") -----------------------------------------------------------


def test_done_in_standby(tmp_path):
    h = Harness(tmp_path, ["Plus bas."], act=True)
    h.feed(silence(1), speech(0.6), silence(1.5))
    assert h.done == ["pagedown"] and h.events == []
    (line,) = h.lines("bare")
    assert line["command"] == "pagedown" and line["acted"] is True


def test_other_short_words_do_nothing(tmp_path):
    h = Harness(tmp_path, ["Un peu plus bas."], act=True)
    h.feed(silence(1), speech(0.6), silence(1.5))
    assert h.done == [] and h.lines("bare")[0]["acted"] is False


def test_done_when_refused_as_the_name(tmp_path):
    h = Harness(tmp_path, ["Plus haut."], act=True, alerts=[(1.6, 0.5)], confirms=[None])
    h.feed(silence(1), speech(0.6), silence(2))
    assert h.done == ["pageup"] and h.events == []


def test_done_before_the_silence_is_over(tmp_path):
    voice = FakeVoice()
    h = Harness(tmp_path, ["Plus bas."], act=True, voice=voice)
    h.feed(silence(1), speech(0.6), silence(0.26))
    assert len(h.heard) == 1 and h.done == []  # transcribed, not done yet
    h.feed(silence(0.1))
    assert h.done == ["pagedown"] and h.lines("bare") == []
    h.feed(silence(0.4))
    (line,) = h.lines("bare")  # once: noted at the end of the silence, its sound learned
    assert h.done == ["pagedown"] and voice.lessons == ["Plus bas."] and len(h.heard) == 1
    assert line["acted"] is True and line["after_s"] == pytest.approx(0.32, abs=0.05)
    assert "cut_short" not in line and "alerted" not in line


def test_words_going_on_make_the_early_transcription_void(tmp_path):
    h = Harness(tmp_path, ["Plus bas.", "Plus bas dans la page."], act=True)
    h.feed(silence(1), speech(0.4), silence(0.26))
    assert h.wanted()
    h.feed(speech(0.4))
    assert not h.wanted()
    h.feed(silence(1))
    assert h.done == [] and len(h.heard) == 2 and h.lines("bare")[0]["command"] is None


def test_speech_again_right_after_the_command_is_noted(tmp_path):
    voice = FakeVoice()
    h = Harness(tmp_path, ["Plus bas."], act=True, voice=voice)
    h.feed(silence(1), speech(0.4), silence(0.4), speech(2), silence(1))
    (line,) = h.lines("bare")
    assert h.done == ["pagedown"] and line["cut_short"] is True and voice.lessons == []


def test_the_same_command_again_at_once(tmp_path):
    h = Harness(tmp_path, ["Plus bas.", "Plus bas."], act=True)
    h.feed(silence(1), speech(0.4), silence(0.4), speech(0.4), silence(1))
    assert h.done == ["pagedown", "pagedown"] and len(h.lines("bare")) == 2


def test_a_slow_transcription_does_not_stop_the_listening(tmp_path):
    waiting = []
    early = EarlyTranscription(run=waiting.append)
    h = Harness(tmp_path, ["Plus bas."], act=True, early=early)
    h.feed(silence(1), speech(0.4), silence(0.5))
    assert len(waiting) == 1 and h.done == []  # still being transcribed
    waiting.pop()()
    h.feed(silence(0.04))
    assert h.done == ["pagedown"]


def test_not_done_after_a_key(tmp_path):
    h = Harness(tmp_path, ["Plus bas."], act=True)
    h.feed(silence(1), speech(0.4), silence(0.26))
    h.listener.reset()
    assert not h.wanted()
    h.feed(silence(1))
    assert h.done == []


def test_a_failing_early_transcription_changes_nothing_else(tmp_path):
    h = Harness(tmp_path, [], act=True)  # (no answer: an error)
    h.feed(silence(1), speech(0.4), silence(1))
    assert h.done == [] and h.lines("bare") == []
    h.answers.append("Plus bas.")
    h.feed(speech(0.4), silence(1))
    assert h.done == ["pagedown"]


@pytest.mark.parametrize("alert_at", [1.6, 2.1])  # (before the command is done, or after)
def test_a_command_is_not_the_name(tmp_path, alert_at):
    """« Descends » alerted as « Jason »: Whisper is not asked for the name."""
    alerts = [(alert_at, 0.5)] if alert_at < 2 else [(1.59, 0.5)]
    h = Harness(tmp_path, ["Plus bas."], act=True, alerts=alerts, confirms=[])
    if alert_at > 2:  # the comparison tells it late (it runs every 0.5 s)
        late, h.listener._voice.alerts = h.listener._voice.alerts, []
        h.feed(silence(1), speech(0.6), silence(0.45))
        h.listener._voice.alerts = late
        h.feed(silence(2))
    else:
        h.feed(silence(1), speech(0.6), silence(2))
    assert h.done == ["pagedown"] and h.events == [] and h.lines("alert") == []
    assert h.lines("bare")[0].get("alerted", False) is (alert_at < 2)


@pytest.mark.parametrize(
    ("text", "once"),
    [("Plus bas. Plus bas. Plus bas.", "plus bas"), ("Monte Monte", "monte"), ("Plus bas.", "Plus bas."),
     ("plus plus bas", "plus plus bas"), ("", "")],
)  # fmt: skip
def test_words_written_several_times(text, once):
    assert without_repeats(text) == once


def test_as_a_follow_up_it_is_not_a_request(tmp_path):
    """The end of the request judged after 0.3 s of silence (Smart Turn), before the utterance
    is said alone (0.6 s): the request waits, then is dropped; nothing goes to the model."""
    h = Harness(tmp_path, ["Plus bas."], act=True, judge=lambda audio: 0.3)
    h.feed(silence(1))
    h.listener.follow_up()
    h.feed(silence(0.7), speech(0.6), silence(2))
    assert h.done == ["pagedown"]
    assert h.events == [WakeEvent.FOLLOW_UP, WakeEvent.WAKE, WakeEvent.STANDBY]
    assert h.listener.last_start == "follow_up" and h.listener.last_end == "bare"
    (capture,) = h.lines("capture")
    assert capture["start"] == "follow_up" and capture["end"] == "bare"
    h.feed(speech(1.5), silence(2))  # back to standby: the name is needed again
    assert WakeEvent.REQUEST not in h.events


def test_a_short_follow_up_request_still_goes(tmp_path):
    h = Harness(tmp_path, ["Merci."], act=True, judge=lambda audio: 0.3)
    h.feed(silence(1))
    h.listener.follow_up()
    h.feed(silence(0.7), speech(0.6), silence(2))
    assert h.done == [] and h.events[-1] is WakeEvent.REQUEST


def test_observed_only_the_follow_up_request_is_not_held(tmp_path):
    h = Harness(tmp_path, ["Plus bas."], judge=lambda audio: 0.3)
    h.feed(silence(1))
    h.listener.follow_up()
    h.feed(silence(0.7), speech(0.6), silence(0.45))
    assert h.events[-1] is WakeEvent.REQUEST and h.heard == []  # sent before being said alone


def test_statistics_of_commands_done():
    records = [
        {"time": "2026-12-21T08:10:00.000", "kind": "bare", "id": "r-1", "command": "pagedown",
         "state": "follow_up", "speech_s": 0.6, "acted": True, "after_s": 0.42, "cut_short": True},
        {"time": "2026-12-21T08:11:00.000", "kind": "bare", "id": "r-2", "command": None,
         "state": "standby", "speech_s": 0.5, "acted": False},
    ]  # fmt: skip
    text = "\n".join(t.wake_stats(records))
    assert "Commandes sans prénom : 2 énoncés courts isolés transcrits" in text
    assert ", touches envoyées 1" in text
    assert "silence avant les touches médiane 0.42 (0.42 à 0.42) s ; suivies aussitôt de parole 1" in text


# --- the user's own words, and the sound of the commands ------------------------------------


def test_the_users_words_replace_the_languages():
    commands = get_rules("fr").bare_commands
    own = user_commands(commands, {"pageup": [], "pagedown": ["  descends ", "page suivante", "…"]})
    assert [c.phrases for c in own] == [("plus haut",), ("descends", "page suivante")]
    assert bare_command("Descends !", own).keys == "pagedown" and bare_command("Plus bas.", own) is None
    assert user_commands(commands, {"pagedown": "descends, en bas"})[1].phrases == ("descends", "en bas")
    assert user_commands(commands, {}) == commands
    assert bare_command("Descend.", own).keys == "pagedown"  # as Whisper writes it at times
    assert bare_command("Descendre", own) is None and bare_command("Décent.", own) is None


def tone_encoder(audio):
    """Stands for the voice encoder: each 20 ms told by its strongest frequencies."""
    frames = audio[: len(audio) // 320 * 320].reshape(-1, 320)
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(320), axis=1)).astype(np.float32)
    return np.concatenate([spectrum, np.full((len(frames), 1), 0.5, dtype=np.float32)], axis=1)


def said(*tones, length=0.4):
    """An utterance as IsolatedUtterance gives it: 0.3 s before, the words, 0.608 s after."""
    n = int(length / len(tones) * SAMPLE_RATE)
    words = [0.6 * np.sin(2 * np.pi * f * np.arange(n) / SAMPLE_RATE) for f in tones]
    return np.concatenate([np.zeros(4800), *words, np.zeros(19 * FRAME)]).astype(np.float32)


UP, DOWN, OTHER = (400, 900), (400, 2500), (3500, 5000)


def learned(path, up=3, down=3):
    commands = get_rules("fr").bare_commands
    voice = CommandVoice(tone_encoder, path)
    for _ in range(up):
        voice.learn(said(*UP), 0.4, "Plus haut.", commands)
    for _ in range(down):
        voice.learn(said(*DOWN), 0.4, "plus bas", commands)
    return voice, commands


def test_a_command_is_recognized_by_its_sound(tmp_path):
    voice, commands = learned(tmp_path / "takes.npz")
    for tones, keys in ((UP, "pageup"), (DOWN, "pagedown")):
        command, distance = voice.guess(said(*tones, length=0.44), commands)
        assert command.keys == keys and distance < 0.2
    command, distance = voice.guess(said(*OTHER), commands)
    assert command is None and distance > 0.2


def test_its_sound_needs_three_takes(tmp_path):
    voice, commands = learned(tmp_path / "takes.npz", up=2, down=0)
    assert voice.guess(said(*UP), commands) == (None, None)
    voice.learn(said(*UP), 0.4, "plus haut", commands)
    assert voice.guess(said(*UP), commands)[0].keys == "pageup"


def test_the_sounds_are_kept_the_last_ones_only(tmp_path):
    path = tmp_path / "data" / "takes.npz"
    _, commands = learned(path, up=KEPT + 3)
    again = CommandVoice(tone_encoder, path)
    assert {p: len(t) for p, t in again.takes.items()} == {"plus haut": KEPT, "plus bas": 3}
    assert again.guess(said(*DOWN), commands)[0].keys == "pagedown"
    path.write_bytes(b"broken")
    assert CommandVoice(tone_encoder, path).takes == {}


def test_the_sounds_of_words_no_longer_used_are_forgotten(tmp_path):
    voice, commands = learned(tmp_path / "takes.npz")
    own = user_commands(commands, {"pagedown": ["descends"]})
    assert voice.guess(said(*DOWN), own)[0] is None
    voice.learn(said(*OTHER), 0.4, "Descends.", own)
    assert set(CommandVoice(tone_encoder, voice.path).takes) == {"plus haut", "descends"}


class FakeVoice:
    def __init__(self, keys=None, distance=0.15):
        self.keys, self.distance, self.lessons = keys, distance, []

    def guess(self, audio, commands):
        return next((c for c in commands if c.keys == self.keys), None), self.distance

    def learn(self, audio, speech_s, text, commands):
        self.lessons.append(text)


def test_misspelled_but_recognized_by_its_sound(tmp_path):
    voice = FakeVoice("pagedown")
    h = Harness(tmp_path, ["C'est bon.", "Plus haut."], act=True, voice=voice)
    h.feed(silence(1), speech(0.4), silence(1.5), speech(0.4), silence(1.5))
    assert h.done == ["pagedown", "pageup"]
    first, second = h.lines("bare")
    assert first["by_voice"] is True and first["distance"] == 0.15 and first["acted"] is True
    assert "by_voice" not in second and "distance" not in second
    assert voice.lessons == ["Plus haut."]  # only what was transcribed is learned


def test_neither_transcribed_nor_alike(tmp_path):
    h = Harness(tmp_path, ["Merci."], act=True, voice=FakeVoice(None, 0.31))
    h.feed(silence(1), speech(0.4), silence(1.5))
    (line,) = h.lines("bare")
    assert h.done == [] and line["command"] is None and line["distance"] == 0.31 and "by_voice" not in line


def test_a_failing_comparison_changes_nothing(tmp_path):
    h = Harness(tmp_path, ["Merci.", "Plus bas."], act=True, voice=object())  # (no such methods)
    h.feed(silence(1), speech(0.4), silence(1.5), speech(0.4), silence(1.5))
    assert h.done == ["pagedown"] and len(h.lines("bare")) == 2
