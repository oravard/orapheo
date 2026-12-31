"""The guide's voice: sentences recorded beforehand, then the computer's voice once it is ready.

Both are behind one speech engine, played by the usual ``Speaker``: the same output, the same
care for outputs that fall asleep. The computer's voice (Pocket TTS) is downloaded and loaded
by ``VoicePreparation``, in the background, while the recorded sentences are heard.
"""

from __future__ import annotations

import enum
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from orapheo.wizard.download import Download, Progress
from orapheo.wizard.texts import VOICES, spoken

log = logging.getLogger(__name__)

SOUNDS = Path(__file__).with_name("sounds")
RATE = 24_000  # Pocket TTS's: the output does not change between a recording and the live voice
# Speech made at least this many times faster than it is said: below, pauses may be heard in it
COMFORTABLE = 1.3


@dataclass(frozen=True)
class VoiceSpeed:
    first_sound_s: float  # before the first sound of a line
    factor: float  # seconds of speech made per second

    @property
    def fluent(self) -> bool:
        return self.factor >= COMFORTABLE


def read_sound(path: Path) -> np.ndarray:
    """An Opus file as mono samples at ``RATE``."""
    import av

    resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
    blocks = []
    with av.open(str(path)) as file:
        for frame in file.decode(audio=0):
            blocks += [f.to_ndarray()[0] for f in resampler.resample(frame)]
    blocks += [f.to_ndarray()[0] for f in resampler.resample(None)]
    return np.concatenate(blocks).astype(np.float32) if blocks else np.zeros(0, dtype=np.float32)


def recordings(language: str) -> dict[str, Path]:
    """The recorded sentences of a language: text -> file. The index holds the text said by each
    file: a text changed since is not said by an old recording."""
    folder = SOUNDS / language
    try:
        index = json.loads((folder / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {text: folder / f"{key}.opus" for key, text in index.items()}


class GuideEngine:
    """Speech engine of the guide (``tts.speaker.SpeechEngine``)."""

    label = "guide"
    sample_rate = RATE

    def __init__(self, language: str) -> None:
        self.language = language
        self.recordings = recordings(language)
        self.live = None  # the computer's voice, once loaded
        self.speed: VoiceSpeed | None = None  # ... measured on its last line
        self.online = None  # an online voice speaking instead of the computer's (``speak_online``)

    def speak_online(self, online) -> None:
        """An online voice chosen because the computer has none, or a slow one: the guide speaks
        with it. Before the engine is used. The computer's voice, if any, reads when it fails."""
        self.online = online
        self.sample_rate = online.sample_rate
        self.recordings = {}  # another voice, another rate

    def load(self) -> None:
        pass

    def can_say(self, text: str) -> bool:
        return self.online is not None or self.live is not None or text in self.recordings

    def stream(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        if text in self.recordings:
            yield read_sound(self.recordings[text])
        elif self.online is not None:
            yield from self._online(text, stop)
        elif self.live is not None:
            yield from self._live(self.live, text, stop)

    def _online(self, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        from orapheo.tts.azure import OnlineVoiceError
        from orapheo.tts.fallback import _resample

        spoke = False
        try:
            for chunk in self.online.stream(self._prepared(text), stop):
                spoke = True
                yield chunk
            return
        except OnlineVoiceError as exc:
            log.warning("The guide's online voice failed: %s", exc)
            if self.live is None or spoke:
                raise
        for chunk in self._live(self.live, text, stop):
            yield _resample(chunk, self.live.sample_rate, self.sample_rate)

    def _prepared(self, text: str) -> str:
        text = spoken(text)
        if self.language == "fr":
            from orapheo.tts.fr import speakable

            text = speakable(text)
        return text

    def _live(self, live, text: str, stop: threading.Event) -> Iterator[np.ndarray]:
        text = self._prepared(text)
        started = time.monotonic()
        first, samples = 0.0, 0
        for chunk in live.stream(text, stop):
            samples += len(chunk)
            first = first or time.monotonic() - started
            yield chunk
        taken = time.monotonic() - started
        if samples and taken > 0 and not stop.is_set():
            self.speed = VoiceSpeed(first, samples / live.sample_rate / taken)
            log.info("Voice: first sound in %.2f s, %.1f times real time", first, self.speed.factor)


class Stage(enum.Enum):
    DOWNLOADING = "downloading"
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


class VoicePreparation:
    """The computer's voice downloaded, then loaded, in the background."""

    def __init__(self, language: str, engine_factory: Callable | None = None, download=None) -> None:
        self.language = language
        self.voice = VOICES.get(language, VOICES["en"])
        self.stage = Stage.DOWNLOADING
        self.error: Exception | None = None
        self.engine = None
        self._factory = engine_factory or self._pocket
        self._download = download or Download(self._files)
        self._thread: threading.Thread | None = None

    def _files(self):
        from orapheo.tts.pocket import files

        return files(self.voice, self.language)

    def _pocket(self):
        from orapheo.tts.pocket import PocketEngine

        return PocketEngine(voice=self.voice, language=self.language)

    @property
    def progress(self) -> Progress:
        return self._download.progress()

    def start(self) -> None:
        """Start, or try again after a failure."""
        if self._thread is not None and self._thread.is_alive():
            return
        if self.stage is Stage.READY:
            return
        self.stage, self.error = Stage.DOWNLOADING, None
        self._thread = threading.Thread(target=self._run, name="guide-voice", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self._download.run()
            self.stage = Stage.LOADING
            engine = self._factory()
            engine.load()
            self.engine = engine
            self.stage = Stage.READY
        except Exception as exc:
            log.warning("The guide's voice could not be prepared", exc_info=True)
            self.error = exc
            self.stage = Stage.FAILED
