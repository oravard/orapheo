"""Azure Speech voices: online speech synthesis, Microsoft's natural French voices.

The free level of a Speech resource (F0) reads 500,000 characters a month, without end date;
beyond, Azure refuses (HTTP 429) and never bills: the answer is then read by Pocket TTS
(``tts/fallback.py``), as when the network or the key fails. The text of the answers is sent to
Microsoft. Only the paid level explicitly grants commercial use of the audio produced: here,
it is only played to the user, with their own key.

REST API (no SDK): the SSML is posted, the raw PCM audio comes back as it is synthesized, and
is played from the first bytes on. The connection is kept open between answers (no new TLS
handshake each time).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Iterator
from xml.sax.saxutils import escape, quoteattr

import numpy as np

from aivoicecontrol.translations import N_

log = logging.getLogger(__name__)

SAMPLE_RATE = 24000
OUTPUT_FORMAT = "raw-24khz-16bit-mono-pcm"
CONNECT_TIMEOUT_S = 3.0
READ_TIMEOUT_S = 6.0  # no audio after this: the answer is read by the fallback voice

# Native French voices of Azure, then English ones (the « Dragon HD » ones are not in the free level).
# Key: Azure's voice name, chosen as ``[tts] voice``.
VOICES = {
    "fr-FR-DeniseNeural": N_("Denise (Azure, en ligne)"),
    "fr-FR-HenriNeural": N_("Henri (Azure, en ligne)"),
    "fr-FR-VivienneMultilingualNeural": N_("Vivienne (Azure, en ligne)"),
    "fr-FR-RemyMultilingualNeural": N_("Rémy (Azure, en ligne)"),
    "fr-FR-LucienMultilingualNeural": N_("Lucien (Azure, en ligne)"),
    "fr-FR-BrigitteNeural": N_("Brigitte (Azure, en ligne)"),
    "fr-FR-AlainNeural": N_("Alain (Azure, en ligne)"),
    "fr-FR-CelesteNeural": N_("Céleste (Azure, en ligne)"),
    "fr-FR-ClaudeNeural": N_("Claude (Azure, en ligne)"),
    "fr-FR-CoralieNeural": N_("Coralie (Azure, en ligne)"),
    "fr-FR-JacquelineNeural": N_("Jacqueline (Azure, en ligne)"),
    "fr-FR-JeromeNeural": N_("Jérôme (Azure, en ligne)"),
    "fr-FR-JosephineNeural": N_("Joséphine (Azure, en ligne)"),
    "fr-FR-MauriceNeural": N_("Maurice (Azure, en ligne)"),
    "fr-FR-YvesNeural": N_("Yves (Azure, en ligne)"),
    "fr-FR-YvetteNeural": N_("Yvette (Azure, en ligne)"),
    # English ones, for an English-speaking user
    "en-US-AvaMultilingualNeural": N_("Ava (Azure, en ligne, anglais)"),
    "en-US-AndrewMultilingualNeural": N_("Andrew (Azure, en ligne, anglais)"),
    "en-GB-SoniaNeural": N_("Sonia (Azure, en ligne, anglais)"),
    "en-GB-RyanNeural": N_("Ryan (Azure, en ligne, anglais)"),
}

_VOICE_NAME = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-\w+Neural$")
_REGION = re.compile(r"^[a-z0-9]+$")


def is_azure_voice(voice: str) -> bool:
    """« fr-FR-DeniseNeural »: an Azure voice (Pocket TTS voices are plain names)."""
    return bool(_VOICE_NAME.match(voice))


class OnlineVoiceError(RuntimeError):
    """The online voice did not read the text; ``pause_s``: don't try it again before."""

    def __init__(self, message: str, pause_s: float = 30.0) -> None:
        super().__init__(message)
        self.pause_s = pause_s


class AzureEngine:
    label = "Azure Speech"
    sample_rate = SAMPLE_RATE

    def __init__(self, *, voice: str, region: str, key: str | None, transport=None) -> None:
        self.voice = voice
        self.region = region.strip().lower()
        self.key = key
        self._transport = transport  # tests
        self._client = None

    @property
    def host(self) -> str:
        return f"https://{self.region}.tts.speech.microsoft.com"

    def check(self) -> None:
        """Raise OnlineVoiceError if the settings are incomplete (no network needed)."""
        if not self.key:
            raise OnlineVoiceError("clé Azure Speech absente (réglages, onglet Commandes vocales)", 3600)
        if not _REGION.match(self.region):
            raise OnlineVoiceError(f"région Azure Speech invalide : « {self.region} »", 3600)
        if not is_azure_voice(self.voice):
            raise OnlineVoiceError(f"voix Azure invalide : « {self.voice} »", 3600)

    def load(self) -> None:
        """Check the key and the voice with the list of voices (not counted in the quota), and
        open the connection that the first answer will reuse."""
        self.check()
        response = self._http().get(f"{self.host}/cognitiveservices/voices/list", headers=self._headers())
        _raise_for_status(response.status_code, response.text)
        names = {v.get("ShortName") for v in response.json()}
        if self.voice not in names:
            raise OnlineVoiceError(f"voix « {self.voice} » inconnue dans la région {self.region}", 3600)

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        self.check()
        headers = {
            **self._headers(),
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": OUTPUT_FORMAT,
        }
        started = time.monotonic()
        first = True
        rest = b""
        import httpx

        try:
            with self._http().stream(
                "POST", f"{self.host}/cognitiveservices/v1", headers=headers, content=ssml(text, self.voice)
            ) as response:
                if response.status_code != 200:
                    _raise_for_status(response.status_code, response.read().decode("utf-8", "replace"))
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
                        log.info("Azure voice: first sound after %.2f s", time.monotonic() - started)
                    yield np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        except httpx.TimeoutException as exc:
            raise OnlineVoiceError("Azure Speech ne répond pas (délai dépassé)", 30) from exc
        except httpx.HTTPError as exc:
            raise OnlineVoiceError(f"Azure Speech injoignable : {exc}", 30) from exc

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _headers(self) -> dict[str, str]:
        return {"Ocp-Apim-Subscription-Key": self.key or "", "User-Agent": "aivoicecontrol"}

    def _http(self):
        if self._client is None:
            import httpx

            timeout = httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
            self._client = httpx.Client(timeout=timeout, transport=self._transport)
        return self._client


def ssml(text: str, voice: str) -> bytes:
    lang = "-".join(voice.split("-")[:2])
    return (
        f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang={quoteattr(lang)}>'
        f"<voice name={quoteattr(voice)}>{escape(text)}</voice></speak>"
    ).encode()


def _raise_for_status(status: int, body: str) -> None:
    if status == 200:
        return
    detail = body.strip()[:200]
    if status == 429:
        raise OnlineVoiceError("Azure Speech : trop de demandes ou quota du mois épuisé", 60)
    if status in (401, 403):
        raise OnlineVoiceError(f"Azure Speech refuse la clé (erreur {status}) {detail}".strip(), 3600)
    if status == 400:
        raise OnlineVoiceError(f"Azure Speech refuse le texte (erreur 400) {detail}".strip(), 0)
    raise OnlineVoiceError(f"Azure Speech : erreur {status} {detail}".strip(), 30)
