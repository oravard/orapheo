"""Speech synthesis: the answers to voice commands read aloud."""

from __future__ import annotations

import random
from datetime import datetime

from aivoicecontrol.config import Config
from aivoicecontrol.translations import tr
from aivoicecontrol.tts.speaker import Speaker

__all__ = [
    "Speaker",
    "create_engine",
    "create_speaker",
    "filler",
    "preview_speaker",
    "sample_sentence",
    "spoken_answer",
    "unavailable",
    "voices",
]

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
    prepare = (lambda text: text) if config.language != "fr" else _french
    engine = create_engine(config)
    return Speaker(
        engine, prepare=prepare, output_device=config.tts.output_device, wake_signal=wake_signal(config)
    )


def preview_speaker(config: Config, key: str | None = None) -> Speaker:
    """The speaker of the voice test (settings window): the chosen voice alone, an online one
    without the local voice behind it, whose reading would hide its errors. ``key``: the key
    typed in the window, not stored yet (Azure's, or the language model's for OpenRouter)."""
    engine = _online_engine(config, key)
    if engine is None:
        return create_speaker(config)
    prepare = (lambda text: text) if config.language != "fr" else _french
    return Speaker(
        engine, prepare=prepare, output_device=config.tts.output_device, wake_signal=wake_signal(config)
    )


TEST_SENTENCES = {
    "fr": "Bonjour, voici ma voix. Il est {time}, et le fichier rapport.pdf vous attend dans Documents.",
    "en": "Hello, this is my voice. It is {time}, and the file report.pdf is waiting in Documents.",
}


def sample_sentence(language: str, now: datetime | None = None) -> str:
    """What the voice test reads: like an answer (an hour, a file name), prepared the same way."""
    now = now or datetime.now()
    return TEST_SENTENCES.get(language, TEST_SENTENCES["en"]).format(time=f"{now:%H:%M}")


def create_engine(config: Config):
    """Pocket TTS, or an online voice (Azure, OpenRouter) with Pocket TTS behind it when
    installed."""
    from aivoicecontrol.tts.pocket import PocketEngine, available

    tts = config.tts
    online = _online_engine(config)
    if online is None:
        return PocketEngine(voice=tts.voice, language=config.language, threads=tts.threads)
    from aivoicecontrol.tts.fallback import FallbackEngine

    local = None
    if available():
        local = PocketEngine(voice=tts.fallback_voice, language=config.language, threads=tts.threads)
    return FallbackEngine(online, local)


def _online_engine(config: Config, key: str | None = None):
    """The online engine of the chosen voice (None: a Pocket TTS voice). ``key``: one typed
    in the settings window, not stored yet."""
    from aivoicecontrol.config import resolve_llm_api_key, resolve_tts_api_key
    from aivoicecontrol.tts.azure import AzureEngine, is_azure_voice
    from aivoicecontrol.tts.openrouter import OpenRouterEngine, is_openrouter_voice

    tts = config.tts
    if is_azure_voice(tts.voice):
        resolve, settings = resolve_tts_api_key, tts
    elif is_openrouter_voice(tts.voice):
        resolve, settings = resolve_llm_api_key, config.llm
    else:
        return None
    if not key:
        try:
            key = resolve(settings)
        except OSError:
            key = None
    if is_azure_voice(tts.voice):
        return AzureEngine(voice=tts.voice, region=tts.azure_region, key=key)
    return OpenRouterEngine(voice=tts.voice, key=key, base_url=config.llm.api_base_url)


def voices(config: Config | None = None) -> dict[str, str]:
    """Voices to choose from: Pocket TTS's when installed, Azure's when set up, OpenRouter's
    when the language model goes through OpenRouter (all of them without configuration: the
    settings window, where they are set up)."""
    from aivoicecontrol.tts import azure, openrouter, pocket

    result = dict(pocket.VOICES) if pocket.available() else {}
    if config is None or online_ready(config):
        result.update(azure.VOICES)
    if config is None or openrouter_ready(config):
        result.update(openrouter.VOICES)
    return result


def online_ready(config: Config) -> bool:
    """An Azure region and key are set (not checked with Azure)."""
    from aivoicecontrol.config import resolve_tts_api_key

    try:
        return bool(config.tts.azure_region.strip() and resolve_tts_api_key(config.tts))
    except OSError:
        return False


def openrouter_ready(config: Config) -> bool:
    """The language model goes through OpenRouter, with a key (not checked with OpenRouter)."""
    from aivoicecontrol.config import resolve_llm_api_key
    from aivoicecontrol.tts.openrouter import is_openrouter

    try:
        return is_openrouter(config.llm.api_base_url) and bool(resolve_llm_api_key(config.llm))
    except OSError:
        return False


def unavailable(config: Config) -> str:
    """Why the answers cannot be read aloud with this configuration ("" when they can)."""
    from aivoicecontrol.tts.azure import is_azure_voice
    from aivoicecontrol.tts.openrouter import is_openrouter_voice
    from aivoicecontrol.tts.pocket import available

    if is_azure_voice(config.tts.voice):
        if online_ready(config) or available():
            return ""
        return (
            "Voix en ligne non réglée (région et clé Azure), lecture locale non installée (option « tts »)."
        )
    if is_openrouter_voice(config.tts.voice):
        if openrouter_ready(config) or available():
            return ""
        return (
            "Voix d'OpenRouter sans clé OpenRouter pour le modèle de langage, lecture locale non "
            "installée (option « tts »)."
        )
    return "" if available() else "Lecture à voix haute non installée (option « tts »)."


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
    return tr("Désolé, la commande n'a pas abouti.") if error else ""


def filler(language: str, previous: str = "", rng: random.Random | None = None) -> str:
    """A short waiting sentence, never the same twice in a row."""
    choices = [f for f in FILLERS.get(language, FILLERS["en"]) if f != previous]
    return (rng or random).choice(choices)
