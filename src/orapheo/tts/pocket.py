"""Pocket TTS (Kyutai): a small speech synthesizer that runs on the processor.

About 100 million parameters: the first sound comes in ~50 ms and speech is computed
several times faster than it is spoken, without using the graphics card (left to Whisper).
Code under MIT licence, model under CC BY 4.0 (attribution: Kyutai); the voices of its
catalogue used here are Kyutai's own recordings (« estelle » is under CC0).

Optional: installed with the ``tts`` extra (it brings PyTorch, processor version).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator

import numpy as np

from orapheo.translations import N_

log = logging.getLogger(__name__)

# Application language → Pocket TTS model
LANGUAGES = {
    "fr": "french",
    "en": "english",
    "de": "german",
    "es": "spanish",
    "it": "italian",
    "pt": "portuguese",
}

# Voices of the catalogue: (label, note). Only « estelle » is a native French speaker.
VOICES = {
    "estelle": N_("Estelle (voix française)"),
    "anna": N_("Anna (accent anglais)"),
    "javert": N_("Javert (accent anglais)"),
    "charles": N_("Charles (accent anglais)"),
    "cosette": N_("Cosette (accent anglais)"),
    "eponine": N_("Éponine (accent anglais)"),
    "fantine": N_("Fantine (accent anglais)"),
    "azelma": N_("Azelma (accent anglais)"),
    "jean": N_("Jean (accent anglais)"),
    "marius": N_("Marius (accent anglais)"),
    "paul": N_("Paul (accent anglais)"),
}


def available() -> bool:
    import importlib.util

    return importlib.util.find_spec("pocket_tts") is not None


def files(voice: str, language: str) -> list[tuple[str, str, str | None]]:
    """What ``load()`` downloads the first time: (repository, file, revision), to download it
    beforehand with its progress (wizard/download.py). Imports PyTorch: not on the interface's
    thread."""
    from pocket_tts.utils.config import CONFIGS_DIR, load_config
    from pocket_tts.utils.utils import get_predefined_voice

    name = LANGUAGES.get(language, "english")
    config = load_config(CONFIGS_DIR / f"{name}.yaml")
    addresses = [
        config.flow_lm.lookup_table.tokenizer_path,
        config.weights_path_without_voice_cloning,
        get_predefined_voice(name, voice),
    ]
    found = []
    for address in addresses:
        path, _, revision = str(address).removeprefix("hf://").partition("@")
        owner, repository, file = path.split("/", 2)
        found.append((f"{owner}/{repository}", file, revision or None))
    return found


class PocketEngine:
    label = "Pocket TTS"

    def __init__(self, *, voice: str = "estelle", language: str = "fr", threads: int = 4) -> None:
        self.voice = voice
        self.language = LANGUAGES.get(language, "english")
        self.threads = threads
        self.sample_rate = 24000
        self._model = None
        self._voice_state = None

    def load(self) -> None:
        try:
            import torch
            from pocket_tts import TTSModel
        except ImportError as exc:
            raise RuntimeError(
                "lecture à voix haute non installée (option « tts » : uv tool install 'orapheo[tts]')"
            ) from exc
        logging.getLogger("pocket_tts").setLevel(logging.WARNING)  # one line per sentence otherwise
        torch.set_num_threads(self.threads)
        model = TTSModel.load_model(language=self.language)
        self._voice_state = model.get_state_for_audio_prompt(self.voice)
        self.sample_rate = model.sample_rate
        self._model = model
        for _ in self.stream("Bonjour.", threading.Event()):  # warm-up: the first answer is not slower
            pass

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        if self._model is None:
            raise RuntimeError("load() must be called first")
        for chunk in self._model.generate_audio_stream(self._voice_state, voice_text(text), stop=stop):
            yield chunk.numpy()


def voice_text(text: str) -> str:
    """The voice's vocabulary has no « … »: it becomes three raw bytes, rarely seen in training,
    and the intonation of « Voyons voir… » came out at random (hanging or finished); « ... » is
    known, and keeps the voice hanging far more often (measured with Smart Turn)."""
    return text.replace("\u2026", "...")
