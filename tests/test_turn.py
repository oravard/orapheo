"""The end of a hands-free request (wake/turn.py) and requests taken back (agent/ticket.py)."""

import threading
from pathlib import Path

import numpy as np
import pytest

from aivoicecontrol.agent.ticket import Ticket
from aivoicecontrol.i18n import get_rules
from aivoicecontrol.wake.turn import TurnJudge, TurnOptions, natural_ending, unfinished

FR = get_rules("fr")
AUDIO = Path(__file__).parent / "corpus" / "audio"

# --- text cues --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "envoie un mail à Paul pour lui dire que...",
        "Cherche moi, euh...",
        "quelle est la météo de",
        "rappelle-moi euh",
        "lance la musique mais",
        "Jason, crée un dossier qui s'appelle facture dans le",
        "va à",
        "je voudrais…",
    ],
)
def test_unfinished_sentences(text):
    assert unfinished(text, FR)


@pytest.mark.parametrize(
    "text",
    [
        "Ouvre le navigateur.",
        "Quel temps fera-t-il demain à Lyon ?",
        "ouvre le dossier Images, non, Vidéos.",
        "Jason ouvre le navigateur,",  # Whisper's comma after a finished request (replay 4.2)
        "ouvre-le",  # a verb and its pronoun
        "ferme-la",
        "vas-y",
        "C'est tout.",
        "rappelle moi demain à 9 heures d'appeler le garage.",
        "",
    ],
)
def test_finished_sentences(text):
    assert not unfinished(text, FR)


@pytest.mark.parametrize(
    "text",
    ["Mets le volume à 50 %, merci.", "Ouvre Firefox s'il te plaît", "Ferme tout, vas-y !", "Éteins, stp."],
)
def test_natural_endings(text):
    assert natural_ending(text, FR)


@pytest.mark.parametrize("text", ["Merci.", "merci beaucoup pour ton aide", "Ouvre le navigateur."])
def test_not_natural_endings(text):
    assert not natural_ending(text, FR)  # « merci » alone is not a request (nor a Whisper filler)


# --- the judge ----------------------------------------------------------------------------------


def judge(text, finished=None):
    intonation = None if finished is None else (lambda audio: finished)
    return TurnJudge(lambda audio: text, FR, intonation=intonation, options=TurnOptions())


@pytest.mark.parametrize(
    ("text", "finished", "needed"),
    [
        ("Ouvre le navigateur.", 0.95, 1.0),  # both say finished
        ("Ouvre le navigateur.", 0.28, 2.5),  # « navigateur » said the French way: intonation doubts
        ("Quelle est la météo ?", 0.01, 2.5),  # suspended voice, punctuated as finished
        ("envoie un mail pour lui dire que...", 0.01, 5.0),  # both say unfinished
        ("Mets le volume à 50 %, merci.", 0.1, 0.3),  # natural ending: at once
        ("Ouvre le navigateur.", None, 2.5),  # no Smart Turn: the text alone, never the shortest
        ("Ouvre le...", None, 5.0),
    ],
)
def test_silence_needed(text, finished, needed):
    assert judge(text, finished)(np.zeros(16000)) == needed


@pytest.mark.parametrize(("text", "needed"), [("Jason,", None), ("Jason ?", None), ("Jason, ouvre.", 1.0)])
def test_name_alone(text, needed):
    j = TurnJudge(lambda audio: text, FR, intonation=lambda audio: 0.9, name="Jason")
    assert j(np.zeros(16000)) == needed


def test_smart_turn_failure_leaves_the_text_alone():
    def broken(audio):
        raise RuntimeError("onnx")

    j = TurnJudge(lambda audio: "Ouvre le navigateur.", FR, intonation=broken)
    assert j(np.zeros(16000)) == 2.5 and j.intonation is None


def test_smart_turn_on_a_recorded_hesitation():
    """turn-01: « Jason, envoie un mail à Paul pour lui dire que… [3 s] la réunion est annulée »
    (the user's voice, spike 4.2): suspended in the pause, finished at the end."""
    from aivoicecontrol.audio.wav import SAMPLE_RATE, read_wav
    from aivoicecontrol.wake import turn

    path = AUDIO / "turn-01_take2.wav"
    if not path.exists():
        pytest.skip("recorded corpus not available")
    try:
        from huggingface_hub import hf_hub_download

        hf_hub_download(turn.REPO, turn.FILENAME, revision=turn.REVISION, local_files_only=True)
    except Exception:
        pytest.skip("Smart Turn model not downloaded")
    audio = read_wav(path)
    model = turn.SmartTurn()
    assert model(audio[: int(4.14 * SAMPLE_RATE)]) < 0.1  # « …pour lui dire que »
    assert model(audio[: int(7.69 * SAMPLE_RATE)]) > 0.5  # « …la réunion est annulée »


# --- ticket -------------------------------------------------------------------------------------


def test_ticket_taken_back_before_any_effect():
    ticket, called = Ticket(), []
    ticket.on_retract(lambda: called.append(1))
    assert ticket.retract() and ticket.retracted and called == [1]
    assert not ticket.commit()  # the agent stops there
    ticket.on_retract(lambda: called.append(2))  # registered late: called at once
    assert called == [1, 2]


def test_committed_ticket_cannot_be_taken_back():
    ticket, called = Ticket(), []
    ticket.on_retract(lambda: called.append(1))
    assert ticket.commit() and ticket.commit()  # several turns
    assert not ticket.retract() and not ticket.retracted and called == []


def test_ticket_race_has_one_winner():
    def race() -> dict:
        ticket, results = Ticket(), {}
        threads = [
            threading.Thread(target=lambda: results.__setitem__("retract", ticket.retract())),
            threading.Thread(target=lambda: results.__setitem__("commit", ticket.commit())),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results

    for _ in range(200):
        results = race()
        assert results["retract"] != results["commit"]


def test_ticket_cancelled_at_any_time():
    stopped, retracted = [], []
    ticket = Ticket()
    ticket.on_stop(lambda: stopped.append(1))
    ticket.on_retract(lambda: retracted.append(1))
    assert ticket.commit()  # a tool was called: too late to take back...
    assert not ticket.retract()
    assert ticket.cancel() and ticket.cancelled and ticket.stopped  # ... not to cancel
    assert stopped == [1] and retracted == []
    assert not ticket.commit() and not ticket.cancel()  # once only
    ticket.on_stop(lambda: stopped.append(2))  # registered late: called at once
    assert stopped == [1, 2]


def test_retracted_ticket_is_not_cancelled():
    ticket = Ticket()
    assert ticket.retract()
    assert not ticket.cancel() and ticket.retracted
