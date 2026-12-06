"""Speech synthesis: the answers to voice commands read aloud."""

from __future__ import annotations

import random

from aivoicecontrol.config import Config
from aivoicecontrol.tts.speaker import Speaker

__all__ = ["Speaker", "create_speaker", "filler", "spoken_answer"]

# Said when the answer takes a while: the user knows the request is being worked on.
FILLERS = {
    "fr": (
        "Voyons voir…",
        "Un instant…",
        "Je regarde ça.",
        "Je m'en occupe.",
        "Une petite seconde…",
        "Alors…",
        "Je réfléchis…",
    ),
    "en": ("Let me see…", "One moment…", "Looking into it.", "On it.", "Just a second…", "Hmm, let's see…"),
}


def create_speaker(config: Config) -> Speaker:
    """The speaker described by the configuration (not started: call ``start()``)."""
    from aivoicecontrol.tts.pocket import PocketEngine

    engine = PocketEngine(voice=config.tts.voice, language=config.language, threads=config.tts.threads)
    prepare = (lambda text: text) if config.language != "fr" else _french
    return Speaker(
        engine, prepare=prepare, output_device=config.tts.output_device, wake_signal=wake_signal(config)
    )


def wake_signal(config: Config) -> tuple[float, float] | None:
    """(Hz, dBFS) of the tone waking the speakers up before an answer; None: no tone."""
    tts = config.tts
    return (tts.wake_signal_hz, tts.wake_signal_db) if -90 <= tts.wake_signal_db < 0 else None


def _french(text: str) -> str:
    from aivoicecontrol.tts.fr import speakable

    return speakable(text)


def spoken_answer(answer: str, error: str = "") -> str:
    """What is read of a command's result: the model's answer, without Markdown; a short
    sentence when it failed (the technical error stays in the notification and the journal)."""
    from aivoicecontrol.agent.journal import plain_text

    if answer.strip():
        return plain_text(answer)
    return "Désolé, la commande n'a pas abouti." if error else ""


def filler(language: str, previous: str = "", rng: random.Random | None = None) -> str:
    """A short waiting sentence, never the same twice in a row."""
    choices = [f for f in FILLERS.get(language, FILLERS["en"]) if f != previous]
    return (rng or random).choice(choices)
