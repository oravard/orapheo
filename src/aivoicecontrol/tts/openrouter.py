"""OpenRouter voices: online speech synthesis with the language model's own key.

When the language model goes through OpenRouter (the default), its key also reads the answers
aloud: nothing more to create or type. Only free models are offered (chosen by the user,
18 December 2026): Fish Audio S3 Pro (its default voice: Fish's public library is made of voices
uploaded by its users, clones of unknown origin, not offered) and HeyGen Voice Turbo (its 10
voices, the same rendering, a different timbre). Both find the language in the text.

The text of the answers is sent to OpenRouter and to the voice's provider. The quotas of the free
voices are not documented: a refusal (or no network, or no answer within a few seconds) is
read by Pocket TTS (``tts/fallback.py``), as with Azure. Nothing says what rights come with the
sound produced: it is only played to the user, with their own key.

API: ``POST <base>/audio/speech`` (``model``, ``input``, ``voice``, ``response_format`` pcm),
raw 16-bit mono PCM coming back as it is synthesized (44.1 kHz for both, said by the
``Content-Type``: ``audio/pcm;rate=44100;channels=1``), played from the first bytes on; errors
come back as JSON. The connection is kept open between answers.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterator

import numpy as np

from aivoicecontrol.translations import N_
from aivoicecontrol.tts.azure import OnlineVoiceError
from aivoicecontrol.tts.fallback import _resample

log = logging.getLogger(__name__)

SAMPLE_RATE = 44100
CONNECT_TIMEOUT_S = 3.0
READ_TIMEOUT_S = 6.0  # no audio after this: the answer is read by the fallback voice
PREFIX = "openrouter/"

FISH = "fish-audio/s3-pro:free"
HEYGEN = "heygen/heygen-voice-1-turbo:free"

# ``[tts] voice`` -> (model, voice of the model or None for its default one)
MODELS: dict[str, tuple[str, str | None]] = {
    "openrouter/fish-s3-pro": (FISH, None),
    **{
        f"openrouter/heygen-{name}": (HEYGEN, name)
        for name in (
            "nadine", "tabitha", "noelle", "meredith", "sabrina",
            "bram", "gareth", "lucian", "weston", "vincent",
        )
    },
}  # fmt: skip

# The first word of each label is the name said to change voice (« mets la voix Nadine »).
VOICES = {
    "openrouter/fish-s3-pro": N_("Fish (Fish Audio S3 Pro, OpenRouter, en ligne)"),
    "openrouter/heygen-nadine": N_("Nadine (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-tabitha": N_("Tabitha (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-noelle": N_("Noelle (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-meredith": N_("Meredith (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-sabrina": N_("Sabrina (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-bram": N_("Bram (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-gareth": N_("Gareth (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-lucian": N_("Lucian (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-weston": N_("Weston (HeyGen, OpenRouter, en ligne)"),
    "openrouter/heygen-vincent": N_("Vincent (HeyGen, OpenRouter, en ligne)"),
}

_RATE = re.compile(r"rate=(\d+)")


def is_openrouter_voice(voice: str) -> bool:
    """« openrouter/heygen-nadine »: a voice read by OpenRouter."""
    return voice.startswith(PREFIX)


def is_openrouter(base_url: str) -> bool:
    """The language model's address is OpenRouter's: its key can read the answers aloud."""
    return "openrouter.ai" in base_url.lower()


class OpenRouterEngine:
    label = "OpenRouter"
    sample_rate = SAMPLE_RATE

    def __init__(self, *, voice: str, key: str | None, base_url: str, transport=None) -> None:
        self.voice = voice
        self.key = key
        self.base_url = base_url.strip().rstrip("/")
        self._transport = transport  # tests
        self._client = None

    def check(self) -> None:
        """Raise OnlineVoiceError if the settings are incomplete (no network needed)."""
        if self.voice not in MODELS:
            raise OnlineVoiceError(f"voix OpenRouter inconnue : « {self.voice} »", 3600)
        if not is_openrouter(self.base_url):
            raise OnlineVoiceError(
                "voix OpenRouter : le modèle de langage ne passe pas par OpenRouter (sa clé lit les "
                "réponses)",
                3600,
            )
        if not self.key:
            raise OnlineVoiceError("clé OpenRouter absente (réglages, onglet Commandes vocales)", 3600)

    def load(self) -> None:
        """Check the settings, and open the connection that the first answer will reuse with a
        look at the voice model (public, not counted)."""
        self.check()
        model = MODELS[self.voice][0]
        response = self._http().get(f"{self.base_url}/audio/speech/models/{model}")
        if response.status_code == 404:
            raise OnlineVoiceError(f"OpenRouter ne propose plus la voix {model}", 3600)
        if response.status_code != 200:
            log.info("OpenRouter voice model not checked (HTTP %s)", response.status_code)

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        self.check()
        model, voice = MODELS[self.voice]
        body: dict[str, str] = {"model": model, "input": text, "response_format": "pcm"}
        if voice:
            body["voice"] = voice
        headers = {"Authorization": f"Bearer {self.key}", "User-Agent": "aivoicecontrol"}
        started = time.monotonic()
        first = True
        rest = b""
        import httpx

        try:
            with self._http().stream(
                "POST", f"{self.base_url}/audio/speech", headers=headers, json=body
            ) as response:
                if response.status_code != 200:
                    _raise_for_status(response.status_code, response.read().decode("utf-8", "replace"))
                rate = _rate(response.headers.get("content-type", ""))
                for data in response.iter_bytes():
                    if stop.is_set():
                        return
                    data = rest + data
                    usable = len(data) - len(data) % 2
                    rest = data[usable:]
                    if not usable:
                        continue
                    if first:
                        first = False
                        log.info("OpenRouter voice: first sound after %.2f s", time.monotonic() - started)
                    audio = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
                    yield _resample(audio, rate, SAMPLE_RATE)
        except httpx.TimeoutException as exc:
            raise OnlineVoiceError("la voix d'OpenRouter ne répond pas (délai dépassé)", 30) from exc
        except httpx.HTTPError as exc:
            raise OnlineVoiceError(f"OpenRouter injoignable : {exc}", 30) from exc

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _http(self):
        if self._client is None:
            import httpx

            timeout = httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
            self._client = httpx.Client(timeout=timeout, transport=self._transport)
        return self._client


def _rate(content_type: str) -> int:
    match = _RATE.search(content_type)
    return int(match.group(1)) if match else SAMPLE_RATE


def _raise_for_status(status: int, body: str) -> None:
    detail = body.strip()[:200]
    if status == 429:
        raise OnlineVoiceError("OpenRouter : trop de demandes ou quota des voix gratuites épuisé", 60)
    if status in (401, 403):
        raise OnlineVoiceError(f"OpenRouter refuse la clé (erreur {status}) {detail}".strip(), 3600)
    if status == 402:
        raise OnlineVoiceError(f"OpenRouter : crédit insuffisant (erreur 402) {detail}".strip(), 3600)
    if status == 404:
        raise OnlineVoiceError(f"OpenRouter ne propose plus cette voix (erreur 404) {detail}".strip(), 3600)
    if status == 400:
        raise OnlineVoiceError(f"OpenRouter refuse le texte (erreur 400) {detail}".strip(), 0)
    raise OnlineVoiceError(f"OpenRouter : erreur {status} {detail}".strip(), 30)
