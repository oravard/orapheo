"""Hands-free mode: the name in a transcription, streaming VAD, standby listening logic."""

import numpy as np
import pytest

from orapheo.audio.wav import SAMPLE_RATE
from orapheo.wake.listener import WakeEvent, WakeListener, WakeOptions
from orapheo.wake.names import is_phrase, name_prompt, starts_with_name, strip_name
from orapheo.wake.vad import FRAME

# --- the name ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["Jason, ouvre le navigateur.", "jason", "JASON !", "Jazon, quel temps fait-il ?", "« Jason, efface »"],
)
def test_name_found_at_the_start(text):
    assert starts_with_name(text, "Jason")


@pytest.mark.parametrize(
    "text",
    [
        "J'ai son numéro",
        "La saison des pluies",
        "J'ai croisé Jason hier",
        "Jésus",
        "",
        "Tu peux dire à Jason",
    ],
)
def test_name_not_found(text):
    assert not starts_with_name(text, "Jason")


def test_name_without_accents_and_with_several_words():
    assert starts_with_name("Poseidon, ouvre le dossier", "Poséidon")
    assert starts_with_name("Orpheus.", "Orphéus")
    assert starts_with_name("Jean-Michel, éteins", "Jean Michel")
    assert not starts_with_name("Jean, éteins", "Jean Michel")


def test_strip_name():
    assert strip_name("Jason, ouvre le navigateur.", "Jason") == "Ouvre le navigateur."
    assert strip_name("Jason. Quel temps fera-t-il ?", "Jason") == "Quel temps fera-t-il ?"
    assert strip_name("Jason.", "Jason") == ""
    assert strip_name("Jean-Michel, éteins la lumière", "Jean Michel") == "Éteins la lumière"
    assert strip_name("Ouvre le navigateur", "Jason") == "Ouvre le navigateur"


def test_name_prompt_is_a_command():
    """Spike 4.1: the name inside a command, never the name alone (Whisper then drops it)."""
    assert name_prompt("Jason", "Ouvre le dossier workspace.") == "Jason, ouvre le dossier workspace."
    assert name_prompt("Jason", None) == "Jason."


def test_listening_phrases():
    from orapheo.i18n import get_rules

    rules = get_rules("fr")
    stop = rules.stop_listening, rules.politeness
    assert is_phrase("Arrête d'écouter.", *stop)
    assert is_phrase("Arrête d'écouter, s'il te plaît !", *stop)
    assert is_phrase("Ferme le micro, merci.", *stop)
    assert not is_phrase("Arrête d'écouter la radio", *stop)
    assert not is_phrase("S'il te plaît", *stop)
    assert is_phrase("Reprends l'écoute", rules.resume_listening, rules.politeness)
    assert is_phrase("Écoute-moi s'il te plaît", rules.resume_listening, rules.politeness)


# --- streaming VAD ----------------------------------------------------------------------------


def test_streaming_vad_matches_the_whole_recording():
    from faster_whisper.vad import get_vad_model

    from orapheo.wake.vad import StreamingVad

    rng = np.random.default_rng(0)
    t = np.arange(SAMPLE_RATE * 2) / SAMPLE_RATE
    audio = (0.3 * np.sin(2 * np.pi * 220 * t) * (t > 0.5) + 0.01 * rng.standard_normal(t.size)).astype(
        np.float32
    )
    audio = audio[: len(audio) // FRAME * FRAME]
    whole = get_vad_model()(audio.copy()).reshape(-1)
    vad = StreamingVad(reset_after_s=0)  # (its state never forgotten, as faster-whisper's)
    streamed = np.concatenate([vad(audio[i : i + 3 * FRAME]) for i in range(0, len(audio), 3 * FRAME)])
    assert np.abs(whole - streamed).max() < 0.05
    assert ((whole > 0.5) == (streamed > 0.5)).all()  # the same speech and silence decisions


def test_streaming_vad_forgets_its_state_without_speech():
    """A second without speech: the state is forgotten, the next frames are analysed as by a
    fresh Silero (its state drifts through long silences: Silero then misses speech)."""
    from orapheo.wake.vad import StreamingVad

    frames = (0.01 * np.random.default_rng(1).standard_normal((80, FRAME))).astype(np.float32)
    vad = StreamingVad(reset_after_s=1.0)
    n = vad._reset_frames
    probs = vad(frames)
    assert (probs < 0.3).all()
    fresh = StreamingVad(reset_after_s=0)
    fresh._context = frames[n - 1, -64:].copy()  # what precedes the frame after the reset
    assert np.allclose(probs[n : 2 * n], fresh(frames[n : 2 * n]), atol=1e-5)
    assert not np.allclose(probs[n : 2 * n], StreamingVad(reset_after_s=0)(frames)[n : 2 * n], atol=1e-3)


def test_streaming_vad_gives_the_same_probabilities_whatever_the_blocks():
    from orapheo.wake.vad import StreamingVad

    rng = np.random.default_rng(2)
    frames = (0.01 * rng.standard_normal((150, FRAME))).astype(np.float32)
    t = np.arange(40 * FRAME) / SAMPLE_RATE
    frames[60:100] += (0.3 * np.sin(2 * np.pi * 220 * t)).reshape(40, FRAME).astype(np.float32)
    whole = StreamingVad()(frames)
    vad = StreamingVad()
    blocks = np.concatenate([vad(frames[i : i + 7]) for i in range(0, len(frames), 7)])
    assert np.allclose(whole, blocks, atol=1e-5)


# --- standby listening ------------------------------------------------------------------------


def speech(seconds):
    return np.ones(int(seconds * SAMPLE_RATE), dtype=np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class Harness:
    """A listener whose « VAD » hears speech in non-zero frames, and whose « Whisper » answers
    from a list."""

    def __init__(self, *answers, busy=False, judge=None, retract=lambda: False, dictation=None, **options):
        self.answers = list(answers)
        self.detected = []
        self.events = []
        self.is_busy = busy
        self.listener = WakeListener(
            "Jason",
            self._detect,
            lambda event, audio: self.events.append((event, audio)),
            vad=lambda frames: (np.abs(frames).max(axis=1) > 0.5).astype(np.float32),
            busy=lambda: self.is_busy,
            options=WakeOptions(**options),
            judge=judge,
            retract=retract,
            dictation=dictation,
        )

    def _detect(self, audio):
        self.detected.append(len(audio) / SAMPLE_RATE)
        return self.answers.pop(0) if self.answers else ""

    def feed(self, *parts):
        for part in parts:
            self.listener.feed(part)

    @property
    def kinds(self):
        return [event for event, _ in self.events]


def test_name_then_request():
    h = Harness("Jason, ouvre le navigateur.")
    h.feed(silence(1), speech(1.5), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    audio = h.events[-1][1]
    # the speech, the moments before it (first syllable) and the silence ending the request
    assert 1.5 + 0.3 <= len(audio) / SAMPLE_RATE <= 1.5 + 0.3 + 1.6
    # checked once, when the utterance ended (its 0.7 s closing silence included)
    assert h.detected == [pytest.approx(0.3 + 1.5 + 0.7, abs=0.05)]


def test_other_speech_is_forgotten():
    h = Harness("Il fait beau aujourd'hui.", "Jason, quelle heure est-il ?")
    h.feed(speech(1), silence(3))  # beyond rejoin_s: not checked again with what follows
    assert h.events == []
    h.feed(speech(1), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    assert len(h.events[-1][1]) / SAMPLE_RATE < 3.5  # the first utterance is not in the request


def test_name_alone_misheard_is_checked_again_with_the_request():
    """Spike 4.1 bis: « Jason » said alone, then a pause, heard « Tschüss »; with the request
    after it, Whisper writes « Jason, quel temps fera-t-il demain à Lyon ? »."""
    h = Harness("Tschüss.", "Jason, quel temps fera-t-il demain à Lyon ?")
    h.feed(silence(1), speech(0.8), silence(1.2), speech(2), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    assert h.detected[1] > 0.3 + 0.8 + 1.2 + 2  # both utterances, with the pause between them
    assert len(h.events[-1][1]) / SAMPLE_RATE > 4  # the request holds the name


def test_long_rejected_utterance_is_not_held():
    h = Harness("Il faudrait penser à acheter du pain.", "Jason, ouvre le navigateur.")
    h.feed(speech(2.5), silence(1), speech(1.5), silence(2))
    assert h.detected[1] < 2.6  # the second utterance alone
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_long_utterance_is_checked_after_the_window():
    h = Harness("Jason, envoie un mail à Paul", window_s=3.0)
    h.feed(speech(5), silence(2))
    assert h.detected == [pytest.approx(3.0, abs=0.05)]
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    assert len(h.events[-1][1]) / SAMPLE_RATE > 5  # the whole request, beyond the window


def test_rejected_utterance_is_not_checked_again():
    h = Harness("La réunion de demain", window_s=1.0)
    h.feed(speech(4), silence(1))
    assert len(h.detected) == 1 and h.events == []


def test_name_alone_waits_for_the_request():
    h = Harness("Jason.", end_silence_s=1.5, wait_after_name_s=6)
    h.feed(speech(0.6), silence(3))  # the user looks for words: longer than end_silence_s
    assert h.kinds == [WakeEvent.WAKE]
    h.feed(speech(1.5), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_name_alone_then_nothing_is_cancelled():
    h = Harness("Jason.", wait_after_name_s=4)
    h.feed(speech(0.6), silence(5))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.CANCEL]


def test_follow_up_without_the_name():
    h = Harness("Jason, ouvre le navigateur.", follow_up_s=5)
    h.feed(speech(1), silence(2))
    h.listener.follow_up()  # the answer
    h.feed(silence(1), speech(1), silence(2))
    assert h.kinds == [
        WakeEvent.WAKE,
        WakeEvent.REQUEST,
        WakeEvent.FOLLOW_UP,
        WakeEvent.WAKE,
        WakeEvent.REQUEST,
    ]
    assert len(h.detected) == 1  # no name looked for in the follow-up


def test_follow_up_ends():
    h = Harness(follow_up_s=3)
    h.listener.follow_up()
    h.feed(silence(4))
    assert h.kinds == [WakeEvent.FOLLOW_UP, WakeEvent.STANDBY]
    h.feed(speech(1), silence(1))
    assert h.kinds == [WakeEvent.FOLLOW_UP, WakeEvent.STANDBY]  # the name is needed again


def test_nothing_heard_while_the_assistant_speaks():
    h = Harness("Jason, ouvre le navigateur.", busy=True, follow_up_s=5)
    h.listener.follow_up()
    h.feed(speech(1), silence(2))
    assert h.events == [] and h.detected == []  # its own voice: never listened to
    h.is_busy = False  # the answer has been read: the follow-up starts only now
    h.feed(silence(0.1))
    assert h.kinds == [WakeEvent.FOLLOW_UP]


def test_reset_abandons_the_capture():
    h = Harness("Jason, ouvre", "")
    h.feed(speech(1), silence(1))
    assert h.kinds == [WakeEvent.WAKE]
    h.listener.reset()  # a key was pressed
    h.feed(speech(1), silence(3))
    assert h.kinds == [WakeEvent.WAKE]


def test_too_long_capture_is_dropped():
    h = Harness("Jason, écris", max_capture_s=4)
    h.feed(speech(6))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.CANCEL]


def test_blocks_of_any_size():
    h = Harness("Jason, ouvre le navigateur.")
    audio = np.concatenate([silence(1), speech(1.5), silence(2)])
    for i in range(0, len(audio), 700):  # not a multiple of the frame
        h.listener.feed(audio[i : i + 700])
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


# --- end of a request: pauses judged, catch-back -----------------------------------------------


class Judge:
    """Silence needed at each pause, given in advance; records the audio judged."""

    def __init__(self, *needed):
        self.needed = list(needed)
        self.heard = []

    def __call__(self, audio):
        self.heard.append(len(audio) / SAMPLE_RATE)
        need = self.needed.pop(0)
        if isinstance(need, Exception):
            raise need
        return need


def test_hanging_pause_does_not_end_the_request():
    """« Jason, envoie un mail à Paul pour lui dire que… » [3 s] « …la réunion est annulée »."""
    judge = Judge(5.0, 1.0)
    h = Harness("Jason, envoie un mail à Paul", judge=judge)
    h.feed(speech(2), silence(3), speech(1.5), silence(1.2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    assert len(h.events[-1][1]) / SAMPLE_RATE > 2 + 3 + 1.5  # one request, the pause inside
    # on everything heard since the name, up to 0.2 s into the pause (even when found with the
    # name, after 0.7 s of silence)
    assert judge.heard[0] == pytest.approx(2 + 0.2, abs=0.07)
    assert judge.heard[1] == pytest.approx(2 + 3 + 1.5 + 0.2, abs=0.07)


def test_finished_sentence_is_sent_after_a_short_silence():
    h = Harness("Jason, ouvre le navigateur.", judge=Judge(1.0))
    h.feed(speech(1.5), silence(1.1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_natural_ending_is_sent_at_once():
    h = Harness("Jason, mets le volume à 50 %, merci.", judge=Judge(0.3, 0.3), follow_up_s=5)
    h.feed(speech(1.5), silence(0.8))  # the name is found after 0.7 s: sent then
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]
    h.feed(silence(1.5))
    h.listener.follow_up()
    h.feed(speech(1.5), silence(0.4))  # without the name: sent 0.3 s after
    assert h.kinds[-2:] == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_pause_judged_once_until_speech_resumes():
    judge = Judge(2.5, 1.0)
    h = Harness("Jason, cherche", judge=judge)
    h.feed(speech(1.5), silence(2), speech(0.2), silence(1.1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST] and len(judge.heard) == 2


def test_name_alone_found_by_the_judge_waits_for_the_request():
    """« Jason » [1 s] « quel temps… »: in standby Whisper wrote « Jason, ouvre le dossier. »
    (the prompt's example), the judge hears the name alone."""
    h = Harness("Jason, ouvre le dossier.", judge=Judge(None, 1.0), wait_after_name_s=6)
    h.feed(speech(0.6), silence(3))
    assert h.kinds == [WakeEvent.WAKE]
    h.feed(speech(1.5), silence(1.1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_a_capture_silent_to_silero_is_judged_whole():
    """The name recognized in the user's voice, said so faintly that Silero heard no speech: the
    silence counted is longer than the capture; all of it is judged (nothing was given to the
    judge, which failed)."""
    judge = Judge(1.0)
    listener = WakeListener("Jason", lambda a: "", lambda e, a: None, judge=judge)
    listener._capture = [np.zeros(FRAME, dtype=np.float32)] * 30
    listener._silence = 3.0
    assert listener._judge_pause() == 1.0
    assert judge.heard == [pytest.approx(30 * FRAME / SAMPLE_RATE)]


def test_judge_failure_falls_back_on_the_fixed_silence():
    h = Harness("Jason, ouvre", judge=Judge(RuntimeError("GPU")), end_silence_s=1.5)
    h.feed(speech(1.5), silence(1.4))
    assert h.kinds == [WakeEvent.WAKE]
    h.feed(silence(0.2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_speech_right_after_sending_takes_the_request_back():
    """« Ouvre le dossier Images. » [1.1 s] « Non, Vidéos »: one request, completed."""
    taken = []
    h = Harness("Jason, ouvre le dossier Images.", judge=Judge(1.0, 1.0),
                retract=lambda: taken.append(1) or True)  # fmt: skip
    h.feed(speech(1.5), silence(1.1), speech(1), silence(1.1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST, WakeEvent.RESUMED, WakeEvent.REQUEST]
    assert taken == [1] and len(h.detected) == 1  # no name needed to go on
    first, last = h.events[1][1], h.events[-1][1]
    assert len(last) / SAMPLE_RATE == pytest.approx(1.5 + 1.1 + 1 + 1.0, abs=0.1)
    assert np.array_equal(last[: len(first)], first)  # the same request, continued


def test_too_late_to_take_back_starts_a_request_without_the_name():
    h = Harness("Jason, ouvre le dossier Images.", judge=Judge(1.0, 1.0), retract=lambda: False)
    h.feed(speech(1.5), silence(1.2), speech(1), silence(1.1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST, WakeEvent.WAKE, WakeEvent.REQUEST]
    assert len(h.detected) == 1
    assert len(h.events[-1][1]) / SAMPLE_RATE < 0.3 + 1 + 1.1 + 0.1  # only what followed


def test_speech_after_the_catch_back_window_needs_the_name():
    taken = []
    h = Harness("Jason, ouvre le navigateur.", "Il fait beau.", judge=Judge(1.0), recover_s=1.0,
                retract=lambda: taken.append(1) or True)  # fmt: skip
    h.feed(speech(1.5), silence(2.2), speech(1), silence(1))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST] and taken == []


def test_no_catch_back_while_the_assistant_speaks():
    taken = []
    h = Harness("Jason, quelle heure est-il ?", judge=Judge(1.0),
                retract=lambda: taken.append(1) or True)  # fmt: skip
    h.feed(speech(1.5), silence(1.05))
    h.is_busy = True  # an answer already read aloud
    h.feed(speech(0.5))
    h.is_busy = False
    h.feed(silence(0.1))
    assert taken == [] and h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_microphone_rate_is_converted():
    h = Harness()
    out = h.listener._to_16k(np.zeros(4800, dtype=np.float32), 48000)
    out = np.concatenate([out, h.listener._to_16k(np.zeros(4800, dtype=np.float32), 48000)])
    assert abs(len(out) - 3200) <= 64


# --- microphone -------------------------------------------------------------------------------


def test_recorder_gives_audio_outside_captures():
    from orapheo.audio.capture import Recorder

    recorder = Recorder(keep_open=True)
    received = []
    recorder.set_listener(lambda chunk, rate: received.append((len(chunk), rate)))
    block = np.zeros((160, 1), dtype=np.float32)
    recorder._callback(block, 160, None, None)
    recorder._capturing = True  # push-to-talk: the audio is the capture's only
    recorder._callback(block, 160, None, None)
    recorder._capturing = False
    recorder.set_listener(None)
    recorder._callback(block, 160, None, None)
    assert received == [(160, SAMPLE_RATE)]


def test_tones():
    from orapheo.audio.tones import RATE, tone

    for kind in ("wake", "end"):
        data = tone(kind)
        assert data.dtype == np.float32 and len(data) == 2 * int(0.07 * RATE)
        assert np.abs(data).max() <= 0.13 and abs(data[0]) < 0.01  # soft, without a click


# --- « laisse tomber » --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Laisse tomber.",
        "Annule !",
        "Oublie ça.",
        "Stop.",
        "Laisse tomber, s'il te plaît.",
        "Ouvre le navigateur, non, laisse tomber.",
        "Ouvre le navigateur. En fait, laisse tomber, merci.",
        "Envoie un mail à Paul… Bon, annule.",
        "non laisse tomber",
        "Abandonne !",
        "Bon, arrête de chercher.",
    ],
)
def test_cancel_phrases(text):
    from orapheo.i18n import get_rules
    from orapheo.wake.names import is_cancel

    assert is_cancel(text, get_rules("fr"))


@pytest.mark.parametrize(
    "text",
    [
        "Vérifie si le vol est annulé.",
        "Annule la réunion de demain.",
        "Laisse la fenêtre ouverte.",
        "Arrête d'écouter.",
        "Dis à Paul de laisser tomber le projet.",
        "Merci.",
        "Abandonne le projet de Paul.",
        "",
    ],
)
def test_not_cancel_phrases(text):
    from orapheo.i18n import get_rules
    from orapheo.wake.names import is_cancel

    assert not is_cancel(text, get_rules("fr"))


# --- answer to a confirmation ---------------------------------------------------------------------


def test_answer_after_the_question_without_the_name():
    answers = []
    h = Harness("Il fait beau.", busy=True)
    h.listener.expect_answer(answers.append, timeout_s=15)
    h.feed(speech(2), silence(1))  # the question read aloud: not heard, and the time not counted
    h.is_busy = False
    h.feed(silence(5), speech(0.5), silence(0.9))
    assert len(answers) == 1 and len(answers[0]) / SAMPLE_RATE == pytest.approx(0.3 + 0.5 + 0.8, abs=0.1)
    assert h.detected == [] and h.kinds == [WakeEvent.WAKE]  # no name looked for, no request
    h.feed(speech(1), silence(1))  # back to standby: the name is needed again
    assert h.kinds == [WakeEvent.WAKE] and len(h.detected) == 1


def test_no_answer_in_time():
    answers = []
    h = Harness()
    h.listener.expect_answer(answers.append, timeout_s=3)
    h.feed(silence(2.9))
    assert answers == []
    h.feed(silence(0.2))
    assert answers == [None]


def test_answer_given_otherwise():
    answers = []
    h = Harness()
    h.listener.expect_answer(answers.append, timeout_s=15)
    h.feed(silence(0.1), speech(0.3))
    h.listener.cancel_answer()  # a click in the window
    h.feed(speech(0.2), silence(2))
    assert answers == []


# --- the computer suspended -------------------------------------------------------------------


def through_the_queue(h, monkeypatch, *blocks):
    """The blocks pushed as the microphone does, each at its clock time, then analysed."""
    clock = {"now": 0.0}
    monkeypatch.setattr("orapheo.wake.listener.time.time", lambda: clock["now"])
    for at, audio in blocks:
        clock["now"] = at
        h.listener.push(audio)
    h.listener._queue.put(None)
    h.listener._run()


def test_follow_up_window_does_not_outlive_a_suspend(monkeypatch):
    h = Harness(follow_up_s=6)
    h.listener.follow_up()
    through_the_queue(h, monkeypatch, (0.0, silence(1)), (1600.0, silence(0.5)), (1601.0, speech(1)))
    assert h.kinds == [WakeEvent.FOLLOW_UP, WakeEvent.STANDBY]


def test_answer_still_being_read_at_the_suspend_opens_no_window(monkeypatch):
    h = Harness(follow_up_s=6, busy=True)
    h.listener.follow_up()
    through_the_queue(h, monkeypatch, (0.0, silence(1)), (1600.0, silence(0.5)))
    h.is_busy = False  # the end of the answer is read after the resume
    h.feed(silence(0.5), speech(1), silence(2))
    assert h.kinds == []


def test_short_interruption_keeps_the_follow_up_window(monkeypatch):
    h = Harness(follow_up_s=6)
    h.listener.follow_up()
    through_the_queue(h, monkeypatch, (0.0, silence(1)), (4.0, speech(1)), (5.0, silence(2)))
    assert h.kinds == [WakeEvent.FOLLOW_UP, WakeEvent.WAKE, WakeEvent.REQUEST]


@pytest.mark.parametrize("read", [True, False])  # the question already read, or being read
def test_expected_answer_is_over_after_a_suspend(monkeypatch, read):
    answers = []
    h = Harness(busy=not read)
    h.listener.expect_answer(answers.append, timeout_s=30)
    through_the_queue(h, monkeypatch, (0.0, silence(1)), (1600.0, silence(0.5)))
    h.is_busy = False
    h.feed(speech(1), silence(1))  # « oui », said in the room: not an answer
    assert answers == [None]


def test_dismissed_request_is_not_taken_back():
    h = Harness("Jason, ouvre le dossier.", retract=lambda: pytest.fail("taken back"), recover_s=2)
    h.feed(speech(1), silence(1.6))
    h.listener.dismiss()  # nobody called
    h.feed(speech(1), silence(2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


# --- streaming dictation ------------------------------------------------------------------


class TextJudge(Judge):
    """A judge that also tells what it heard (as TurnJudge does)."""

    def __init__(self, text, *needed):
        super().__init__(*needed)
        self.text = text
        self.last_text = ""

    def __call__(self, audio):
        self.last_text = self.text
        return super().__call__(audio)


class FakeStream:
    def __init__(self):
        self.speech = self.frames = 0
        self.done = False
        self.finished = []

    def feed(self, frame, prob):
        self.frames += 1
        self.speech += prob > 0.5

    def finish(self, reason):
        self.finished.append(reason)
        self.done = True


def test_dictation_request_starts_a_streaming_dictation():
    stream = FakeStream()
    asked = []

    def dictation(heard):
        asked.append(heard)
        return stream if "dictée" in heard else None

    h = Harness("Jason, dictée.", judge=TextJudge("Jason, dictée.", 1.0), dictation=dictation)
    h.feed(speech(1.5), silence(0.8))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.DICTATION]  # not sent as a request
    assert asked == ["Jason, dictée."]
    assert h.listener.dictating
    h.feed(speech(2), silence(3))
    assert stream.speech == pytest.approx(2 / (FRAME / SAMPLE_RATE), abs=2)  # the audio goes to it
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.DICTATION]  # nothing else: no request, no name


def test_other_requests_are_still_sent():
    h = Harness(
        "Jason, ouvre le navigateur.",
        judge=TextJudge("Jason, ouvre le navigateur.", 1.0),
        dictation=lambda heard: None,
    )
    h.feed(speech(1.5), silence(1.2))
    assert h.kinds == [WakeEvent.WAKE, WakeEvent.REQUEST]


def test_a_key_ends_the_dictation():
    from orapheo.dictation.stream import DictationEnd

    stream = FakeStream()
    h = Harness("Jason, dictée.", judge=TextJudge("Jason, dictée.", 1.0), dictation=lambda heard: stream)
    h.feed(speech(1.5), silence(0.8), speech(1))
    h.listener.reset()
    h.listener._sync()  # (the listening thread, woken up by reset())
    assert stream.finished == [DictationEnd.KEY]
    assert not h.listener.dictating


def test_the_dictation_over_standby_resumes():
    stream = FakeStream()
    h = Harness("Jason, dictée.", "Jason, ouvre le navigateur.", judge=TextJudge("Jason, dictée.", 1.0, 1.0))
    h.listener._start_dictation = lambda heard: stream if "dictée" in heard else None
    h.feed(speech(1.5), silence(0.8))
    stream.done = True  # « Jason, c'est fini »
    h.feed(silence(0.5))
    assert not h.listener.dictating
    h.listener._judge.text = "Jason, ouvre le navigateur."
    h.feed(speech(1.5), silence(1.2))
    assert h.kinds[-2:] == [WakeEvent.WAKE, WakeEvent.REQUEST]
