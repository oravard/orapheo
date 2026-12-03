"""Cloud transcription through any OpenAI-compatible ``/audio/transcriptions`` endpoint.

Works with Groq, OpenRouter, OpenAI and local servers exposing the same API.
"""

from __future__ import annotations

import logging
import time

import httpx
import numpy as np

from aivoicecontrol.audio import to_wav_bytes
from aivoicecontrol.stt.base import SttEngine, SttError

log = logging.getLogger(__name__)


class OpenAICompatEngine(SttEngine):
    name = "openai"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        language: str = "fr",
        timeout_s: float = 30.0,
        max_retries: int = 3,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self.language = language
        self.max_retries = max_retries
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(base_url=base_url, headers=headers, timeout=timeout_s)

    @property
    def label(self) -> str:
        return f"{self.name}/{self.model}"

    def transcribe(self, audio: np.ndarray, *, prompt: str | None = None) -> str:
        if audio.size == 0:
            return ""
        data = {"model": self.model, "language": self.language, "response_format": "json", "temperature": "0"}
        if prompt:
            data["prompt"] = prompt
        wav = to_wav_bytes(audio)
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._client.post(
                    "/audio/transcriptions", data=data, files={"file": ("audio.wav", wav, "audio/wav")}
                )
            except httpx.HTTPError as exc:
                raise SttError(f"Transcription request failed: {exc}") from exc
            if resp.status_code == 429:
                if attempt == self.max_retries:
                    break
                wait = float(resp.headers.get("retry-after", "2"))
                log.warning("Rate limited by the API, retrying in %.0fs", wait)
                time.sleep(wait)
                continue
            if resp.status_code != 200:
                raise SttError(f"Transcription API error {resp.status_code}: {resp.text[:200]}")
            return resp.json()["text"].strip()
        raise SttError("Transcription API rate limit: too many retries")
