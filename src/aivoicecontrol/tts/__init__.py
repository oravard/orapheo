"""Speech synthesis: the answers to voice commands read aloud."""

from __future__ import annotations

from aivoicecontrol.config import Config
from aivoicecontrol.tts.speaker import Speaker

__all__ = ["Speaker", "create_speaker", "spoken_answer"]


def create_speaker(config: Config) -> Speaker:
    """The speaker described by the configuration (not started: call ``start()``)."""
    from aivoicecontrol.tts.pocket import PocketEngine

    engine = PocketEngine(voice=config.tts.voice, language=config.language, threads=config.tts.threads)
    prepare = (lambda text: text) if config.language != "fr" else _french
    return Speaker(engine, prepare=prepare, output_device=config.tts.output_device)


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
