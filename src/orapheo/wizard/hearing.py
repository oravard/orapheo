"""The transcription prepared for the guide: a model chosen for this computer, downloaded, loaded,
and timed on a sentence (stt/speed.py), in the background.

The user has nothing to know about models. A recent NVIDIA card gets the large one; an older or
a smaller one, or the processor, the small one. When the card cannot hold it after all (another
program uses its memory), a lighter choice is made.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from orapheo.stt import speed as stt_speed
from orapheo.stt.speed import Speed
from orapheo.wizard.download import Download, File, Progress
from orapheo.wizard.voice import Stage

log = logging.getLogger(__name__)

LARGE, SMALL = "large-v3-turbo", "small"
LARGE_NEEDS_GB = 3.0  # the card's whole memory: the model takes 2, the display the rest
# The large model takes about five times longer: offered when the small one is this quick
ROOM_FOR_LARGE_S = 0.5
QUIET_WAIT_S = 90.0
PATTERNS = ("config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.")


@dataclass(frozen=True)
class Choice:
    model: str
    device: str = "auto"  # as in the configuration


def choose() -> Choice:
    """The model for this computer."""
    from orapheo.stt.gpu_state import gpu_memory_gb
    from orapheo.stt.local import computes_float16

    if not computes_float16():  # no card, or an older one: the large model takes over a second
        return Choice(SMALL)
    memory = gpu_memory_gb()
    return Choice(LARGE if memory is None or memory >= LARGE_NEEDS_GB else SMALL)


def lighter(choice: Choice) -> Choice | None:
    if choice.device == "cpu":
        return None
    return Choice(SMALL) if choice.model != SMALL else Choice(SMALL, "cpu")


def whisper_files(model: str) -> list[File]:
    """What ``faster_whisper.utils.download_model`` would bring, the model itself last: it is
    what tells that everything is there (``stt.speed.is_downloaded``)."""
    if stt_speed.is_downloaded(model):
        return []
    from faster_whisper.utils import _MODELS
    from huggingface_hub import HfApi

    repository = _MODELS.get(model, model)
    names = [n for n in HfApi().list_repo_files(repository) if n.startswith(PATTERNS)]
    return [(repository, name, None) for name in [*names, "model.bin"]]


class HearingPreparation:
    def __init__(
        self,
        quiet: Callable[[], bool] = lambda: True,
        *,
        choose: Callable[[], Choice] = choose,
        engine_factory: Callable | None = None,
        load_and_time: Callable = stt_speed.load_and_time,
        download_factory: Callable[[str], Download] | None = None,
    ) -> None:
        """``quiet()``: the guide is not speaking. On the processor, the model is loaded and timed
        then: together, the voice would break and the time be wrong."""
        self.stage = Stage.DOWNLOADING
        self.error: Exception | None = None
        self.choice: Choice | None = None
        self.speed: Speed | None = None
        self.engine = None
        self._quiet = quiet
        self._choose = choose
        self._new_engine = engine_factory or self._whisper
        self._load_and_time = load_and_time
        self._new_download = download_factory or (lambda model: Download(lambda: whisper_files(model)))
        self._download: Download | None = None
        self._tried_large = False
        self._thread: threading.Thread | None = None
        self._closed = False

    @staticmethod
    def _whisper(choice: Choice):
        from orapheo.stt.local import FasterWhisperEngine

        return FasterWhisperEngine(choice.model, device=choice.device)

    @property
    def progress(self) -> Progress:
        return self._download.progress() if self._download is not None else Progress()

    def start(self) -> None:
        """Start, or try again after a failure."""
        if self._thread is not None and self._thread.is_alive():
            return
        if self.stage is Stage.READY:
            return
        self.stage, self.error = Stage.DOWNLOADING, None
        self._thread = threading.Thread(target=self._run, name="guide-hearing", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            choice = self.choice or self._choose()
            while True:
                self.choice = choice
                self._tried_large |= choice.model == LARGE
                self.stage = Stage.DOWNLOADING
                self._download = self._new_download(choice.model)
                self._download.run()
                self.stage = Stage.LOADING
                try:
                    self._load(choice)
                    break
                except Exception as exc:
                    following = lighter(choice)
                    if following is None:
                        raise
                    log.warning("%s cannot work here (%s): %s tried", choice, exc, following)
                    choice = following
            self.stage = Stage.READY
        except Exception as exc:
            log.warning("The transcription could not be prepared", exc_info=True)
            self.error = exc
            self.stage = Stage.FAILED

    def _load(self, choice: Choice) -> None:
        deadline = time.monotonic() + QUIET_WAIT_S
        while not self._quiet() and not self._closed and time.monotonic() < deadline:
            time.sleep(0.1)
        engine = self._new_engine(choice)
        self.speed = self._load_and_time(engine)
        self.engine = engine
        if self._closed:
            engine.close()

    # --- a more accurate model, on request ---

    @property
    def can_improve(self) -> bool:
        """The large model was not chosen, but could be quick enough."""
        return (
            self.stage is Stage.READY
            and not self._tried_large
            and self.speed is not None
            and self.speed.seconds <= ROOM_FOR_LARGE_S
        )

    def improve(self) -> None:
        """Prepare the large model instead (back to the small one if it cannot work)."""
        engine, self.engine = self.engine, None
        self.choice = Choice(LARGE, self.choice.device if self.choice else "auto")
        self.stage = Stage.DOWNLOADING
        if engine is not None:
            engine.close()
        self.start()

    def transcribe(self, audio: np.ndarray, language: str) -> tuple[str, float]:
        """(the text, the seconds it took). On a working thread."""
        started = time.monotonic()
        text = self.engine.transcribe(audio, language=language)
        return text, time.monotonic() - started

    def give_up(self):
        """The engine, loaded, for Orapheo itself: no longer closed with the guide."""
        engine, self.engine = self.engine, None
        return engine

    def close(self) -> None:
        self._closed = True
        engine, self.engine = self.engine, None
        if engine is not None:
            engine.close()
