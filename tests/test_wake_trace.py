"""The hands-free listening's trace (wake/trace.py): alerts, captures, results, statistics."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from orapheo.agent.ticket import Ticket
from orapheo.audio.wav import SAMPLE_RATE
from orapheo.dictation.pipeline import Stage, Status
from orapheo.wake import trace as t
from orapheo.wake import voice as v
from orapheo.wake.listener import WakeEvent, WakeListener, WakeOptions
from orapheo.wake.names import name_index


class FakeMatcher:
    """Alerts at the given audio times (seconds): (time of the name's end, its length)."""

    def __init__(self, alerts):
        self.alerts = list(alerts)
        self.received = 0

    def reset(self):
        pass

    def background(self, audio):
        return []

    def push(self, audio, *, active=True):
        self.received += len(audio)
        now = self.received / SAMPLE_RATE
        out = []
        while self.alerts and self.alerts[0][0] <= now:
            end, length = self.alerts.pop(0)
            out.append(v.Alert(0.3, now - end + length, now - end, "far", 12))
        return out


def speech(seconds):
    return np.ones(int(seconds * SAMPLE_RATE), dtype=np.float32) * 0.6


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class Harness:
    def __init__(self, tmp_path, alerts, confirms, *, text=False, **options):
        self.trace = t.WakeTrace(tmp_path / "wake.jsonl", text=text, sound_dir=tmp_path / "sounds")
        self.confirms = list(confirms)
        self.events = []

        def confirm(audio, at):
            answer = self.confirms.pop(0)
            confirm.details = {"heard": f"Jason, {answer}" if answer is not None else "Teddy, parti.",
                               "name_prob": 0.9 if answer is not None else None, "words": 3}  # fmt: skip
            return answer

        self.listener = WakeListener(
            "Jason",
            lambda audio: pytest.fail("no transcription of every utterance in the user's voice"),
            lambda event, audio: self.events.append(event),
            vad=lambda frames: (np.abs(frames).max(axis=1) > 0.5).astype(np.float32),
            options=WakeOptions(**options),
            voice=FakeMatcher(alerts),
            confirm=confirm,
            trace=self.trace,
        )

    def feed(self, *parts):
        for part in parts:
            self.listener.feed(part)

    def lines(self, kind=None):
        try:
            records = [json.loads(x) for x in self.trace.path.read_text().splitlines()]
        except FileNotFoundError:
            return []
        return [r for r in records if kind is None or r["kind"] == kind]


def test_confirmed_alert_and_its_request_without_text_nor_sound(tmp_path):
    h = Harness(tmp_path, [(1.5, 0.5)], ["ouvre le dossier."])
    h.feed(silence(1), speech(2.5), silence(2))
    assert h.events == [WakeEvent.WAKE, WakeEvent.REQUEST]
    (alert,) = h.lines("alert")
    assert alert["confirmed"] and not alert["alone"]
    assert alert["score"] == 0.3 and alert["position"] == "far" and alert["template"] == 12
    assert alert["name_prob"] == 0.9 and alert["name_s"] == pytest.approx(0.5, abs=0.05)
    assert alert["level_db"] > alert["floor_db"] - 1 if alert["floor_db"] is not None else True
    (capture,) = h.lines("capture")
    assert capture["start"] == "name" and capture["end"] == "request" and capture["alert"] == alert["id"]
    assert capture["duration_s"] > 1.0
    assert h.listener.last_capture == capture["id"]
    assert h.listener.last_start == "name" and h.listener.last_score == 0.3  # (FakeMatcher's)
    assert "heard" not in alert and "sound" not in alert and "sound" not in capture
    assert not (tmp_path / "sounds").exists()


def test_refused_alert_is_noted(tmp_path):
    h = Harness(tmp_path, [(2.0, 0.4)], [None])
    h.feed(speech(4), silence(2))
    assert h.events == []
    (alert,) = h.lines("alert")
    assert not alert["confirmed"] and alert["name_prob"] is None
    assert h.lines("capture") == []


def test_name_alone_then_nothing(tmp_path):
    h = Harness(tmp_path, [(1.5, 0.5)], [""], wait_after_name_s=2.0)
    h.feed(silence(1), speech(0.5), silence(4))
    assert h.events == [WakeEvent.WAKE, WakeEvent.CANCEL]
    assert h.lines("alert")[0]["alone"]
    assert h.lines("capture")[0]["end"] == "alone"


def test_follow_up_capture(tmp_path):
    h = Harness(tmp_path, [], [])
    h.feed(silence(1))
    h.listener.follow_up()
    h.feed(silence(0.5), speech(1), silence(2))
    (capture,) = h.lines("capture")
    assert capture["start"] == "follow_up" and capture["end"] == "request" and capture["alert"] is None


def test_capture_ended_by_a_key(tmp_path):
    h = Harness(tmp_path, [(1.5, 0.5)], ["ouvre le dossier"])
    h.feed(silence(1), speech(2.6))
    assert h.events == [WakeEvent.WAKE]
    h.listener.reset()
    h.feed(silence(0.1))
    assert h.lines("capture")[0]["end"] == "key"


def test_text_and_sound_with_the_option(tmp_path):
    h = Harness(tmp_path, [(1.5, 0.5)], ["ouvre le dossier."], text=True)
    h.feed(silence(1), speech(2.5), silence(2))
    (alert,) = h.lines("alert")
    (capture,) = h.lines("capture")
    assert alert["heard"] == "Jason, ouvre le dossier."
    clip = tmp_path / "sounds" / alert["sound"]
    assert clip.is_file() and (tmp_path / "sounds" / capture["sound"]).is_file()
    seconds = (clip.stat().st_size - 44) / 2 / SAMPLE_RATE
    start, end = alert["clip_name"]
    assert 0 <= start < end <= seconds  # the name's place in the clip


def test_option_switch(tmp_path):
    assert not t.WakeTrace(tmp_path / "a.jsonl").text
    t.keep_text_and_sound()
    try:
        assert t.WakeTrace(tmp_path / "a.jsonl").text
    finally:
        t.keep_text_and_sound(False)


def test_listening_time(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "LISTEN_EVERY_S", 3.0)
    h = Harness(tmp_path, [], [])
    h.feed(silence(2), speech(1.5))
    (listen,) = h.lines("listen")
    assert listen["audio_s"] == pytest.approx(3.0, abs=0.05)
    assert listen["speech_s"] == pytest.approx(1.0, abs=0.1)
    assert listen["busy_s"] == 0 and listen["follow_ups"] == 0
    h.trace.stop()
    assert len(h.lines("listen")) == 2


def test_result_linked_to_its_capture(tmp_path):
    trace = t.WakeTrace(tmp_path / "wake.jsonl")
    ticket, other = Ticket(), Ticket()
    trace.link(ticket, "run-3")
    trace.result(other, "request", raw="secret")  # not a traced capture: nothing
    trace.result(ticket, "no_speech", raw="secret", words=0)
    trace.result(ticket, "request", raw="secret")  # once only
    (line,) = [json.loads(x) for x in trace.path.read_text().splitlines()]
    assert line["id"] == "run-3" and line["stage"] == "no_speech" and "heard" not in line


def test_service_notes_what_the_transcription_made_of_a_request(tmp_path):
    from orapheo.dictation.service import DictationService

    trace = t.WakeTrace(tmp_path / "wake.jsonl")
    service = SimpleNamespace(
        config=SimpleNamespace(
            wake=SimpleNamespace(name="Jason"), dictation=SimpleNamespace(vocabulary=["AIVoiceControl"])
        ),
        _wake_trace=trace,
        _dropped_requests=set(),
    )
    calls = (("Jason, AIVoiceControl.", "a"), ("Teddy, il est parti.", "b"), ("Salut !", "c"))
    for raw, ident in calls:
        ticket = Ticket()
        if ident == "c":
            service._dropped_requests.add(ticket)
        trace.link(ticket, ident)
        status = Status(Stage.REQUEST, text=raw, raw=raw, wake=True, ticket=ticket)
        DictationService._trace_result(service, status)
    first, second, third = [json.loads(x) for x in trace.path.read_text().splitlines()]
    assert third["stage"] == "not_called" and first["stage"] == "request"
    assert first["vocabulary_only"] and first["name_in_text"]
    assert not second["vocabulary_only"] and not second["name_in_text"] and second["words"] == 4


def test_name_index():
    words = [(" Bon,", 0.0, 0.3), (" Jason,", 1.0, 1.4), (" ouvre", 1.5, 1.8)]
    assert name_index(words, "Jason", 1.4) == 1
    assert name_index(words, "Jason", 4.0) is None
    assert name_index([(" Teddy,", 1.0, 1.4)], "Jason", 1.4) is None


def test_statistics():
    records = [
        {"time": "2026-12-20T08:00:00.000", "kind": "start", "name": "jason", "voice": True,
         "templates": 15, "threshold": 0.36, "trace": True},
        {"time": "2026-12-20T09:00:00.000", "kind": "listen", "audio_s": 3600.0, "busy_s": 0.0,
         "capture_s": 0.0, "speech_s": 600.0, "compare_s": 900.0, "follow_ups": 2, "floor_db": -60.0},
        {"time": "2026-12-20T09:00:01.000", "kind": "alert", "id": "r-1", "score": 0.3,
         "position": "far", "confirmed": True, "name_prob": 0.4, "level_db": -40.0, "floor_db": -60.0},
        {"time": "2026-12-20T09:00:02.000", "kind": "alert", "id": "r-2", "score": 0.34,
         "position": "near", "confirmed": False, "name_prob": None, "echo": "refused"},
        {"time": "2026-12-20T09:00:03.000", "kind": "capture", "id": "r-3", "start": "name",
         "end": "request", "alert": "r-1", "duration_s": 3.0},
        {"time": "2026-12-20T09:00:04.000", "kind": "result", "id": "r-3", "stage": "request",
         "vocabulary_only": True, "name_in_text": False},
    ]  # fmt: skip
    text = "\n".join(t.wake_stats(records))
    assert "prénom « jason », à la voix, 15 prises" in text
    assert "Alertes du prénom : 2 (2.0 par heure de veille, 12.0 par heure de parole)" in text
    assert "confirmées par Whisper 1" in text and "refusées 1" in text
    assert "après le prénom (voix) : 1 (demande 1)" in text
    assert "vérifié par deux autres amorces : 1 (gardées 0, refusées 1)" in text
    assert (
        "réduites au vocabulaire (bruit) : 1" in text
        and "sans le prénom dans la transcription : 1 sur 1" in text
    )
    assert t.wake_stats([]) == ["Aucune écoute mains libres dans le journal de la veille."]


def test_journal_stats_show_the_listening(capsys):
    from orapheo.__main__ import main

    trace = t.WakeTrace()
    trace.write("start", name="jason", voice=True, templates=15, threshold=0.36)
    assert main(["journal", "--stats", "--days", "1"]) == 0
    out = capsys.readouterr().out
    assert "Écoute mains libres" in out and "wake.jsonl" in out
