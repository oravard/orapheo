"""Local transcription with faster-whisper (CTranslate2)."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from orapheo.stt.base import SttEngine, SttError

log = logging.getLogger(__name__)

# On a GPU, in order of preference: float16 where the card computes it (from Volta on, compute
# capability 7.0), else int8 weights computed in float32: a Pascal card (GTX 10xx) refuses
# float16, and float32 does not fit beside the display in 4 GB (34 s a sentence on a GTX 1050 Ti,
# 2 s in int8_float32).
GPU_COMPUTE_TYPES = ("float16", "int8_float32", "int8", "float32")

# One model loaded at a time, and none during a speed measurement (stt/speed.py): a small card
# does not hold two.
LOADING = threading.RLock()
# A model too big for the card failed to load: CTranslate2 keeps what it had already taken (1.4 GB
# seen) until a model leaves the card. The next one would load, then lack room to transcribe.
_leftovers = False
BRIEF_TOKENS = 40  # transcribe_brief: the prompt and a few words, not an endless repetition
CLOSE_WAIT_S = 2.0  # for the end of a transcription, when closing


@dataclass(frozen=True)
class Gpu:
    """What CTranslate2 can compute on here."""

    present: bool  # an NVIDIA card with its driver
    missing: tuple[str, ...] = ()  # libraries that cannot be loaded (installed without cuda)

    @property
    def usable(self) -> bool:
        return self.present and not self.missing


def find_gpu() -> Gpu:
    from orapheo.stt.cuda_libs import missing_cuda_libs, preload_nvidia_libs

    preload_nvidia_libs()
    import ctranslate2

    if ctranslate2.get_cuda_device_count() == 0:
        return Gpu(False)
    return Gpu(True, tuple(missing_cuda_libs()))


def _gpu_compute_type() -> str:
    import ctranslate2

    try:
        supported = ctranslate2.get_supported_compute_types("cuda")
    except Exception:  # no usable CUDA here: the model load will tell
        return "float16"
    return next((t for t in GPU_COMPUTE_TYPES if t in supported), "float32")


def computes_float16() -> bool:
    """A GPU computing float16 is usable here (from Volta on): large models answer at once.
    On an older card (GTX 10xx) or the processor, large-v3-turbo takes over a second for a
    few seconds of audio (1.3 s on a GTX 1050 Ti, small 0.4 s)."""
    try:
        if not find_gpu().usable:
            return False
        import ctranslate2

        return "float16" in ctranslate2.get_supported_compute_types("cuda")
    except Exception:
        return False


class FasterWhisperEngine(SttEngine):
    name = "local"

    def __init__(
        self,
        model: str = "large-v3-turbo",
        *,
        language: str = "fr",
        device: str = "auto",
        compute_type: str = "auto",
        beam_size: int = 5,
    ) -> None:
        self.model_name = model
        self.language = language
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self._model = None
        self.on_gpu = False  # known once loaded
        self._turn = threading.Condition()
        self._running = 0  # transcriptions under way
        self._aside = False  # the card lent to another model (set_aside)
        self._closed = False

    @property
    def label(self) -> str:
        return f"{self.name}/{self.model_name}"

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _resolve_device(self) -> tuple[str, str]:
        device = self.device
        if device in ("auto", "cuda"):
            gpu = find_gpu()
            missing = ", ".join(gpu.missing)
            if device == "cuda" and not gpu.present:
                raise SttError("CUDA requested but no usable GPU was found")
            if device == "cuda" and missing:
                raise SttError(f"CUDA requested but {missing} cannot be loaded")
            if missing:
                log.warning(
                    "NVIDIA GPU found but %s cannot be loaded (installed without the cuda option?): "
                    "transcribing on the processor",
                    missing,
                )
            device = "cuda" if gpu.usable else "cpu"
        compute_type = self.compute_type
        if compute_type == "auto":
            compute_type = _gpu_compute_type() if device == "cuda" else "int8"
        return device, compute_type

    def load(self) -> None:
        if self._model is not None:
            return
        with LOADING:
            if self._model is None:  # not loaded by another thread meanwhile
                self._load()

    def _load(self) -> None:
        global _leftovers
        from faster_whisper import WhisperModel

        device, compute_type = self._resolve_device()
        log.info("Loading %s on %s (%s)", self.model_name, device, compute_type)
        try:
            try:  # cached model: no network access at all (offline, nothing disclosed)
                model = WhisperModel(
                    self.model_name, device=device, compute_type=compute_type, local_files_only=True
                )
            except Exception as cached_exc:
                if not _is_missing_model(cached_exc):
                    raise
                log.info("Model %s not cached: downloading it", self.model_name)
                model = WhisperModel(self.model_name, device=device, compute_type=compute_type)
            if device == "cuda" and _leftovers:
                model.model.unload_model(to_cpu=True)
                model.model.load_model()
                _leftovers = False
        except Exception as exc:  # model download / CUDA init errors
            if device == "cuda" and "out of memory" in str(exc).lower():
                _leftovers = True
            raise SttError(f"Could not load model {self.model_name}: {exc}") from exc
        self.on_gpu = device == "cuda"
        self._model = model

    def close(self) -> None:
        """Free the model's memory, for good: not left to Python's garbage collection, the
        objects of a stopped service refer to one another (the models chosen one after the
        other stayed on the card until it was full). A transcription under way is waited for a
        little, else it frees the model when it ends."""
        with self._turn:
            self._closed = True
            self._turn.notify_all()  # those waiting for the model set aside give up
            self._turn.wait_for(lambda: self._running == 0, timeout=CLOSE_WAIT_S)
            if self._running == 0 and not self._aside:
                self._free()

    def _free(self) -> None:
        model, self._model, self.on_gpu = self._model, None, False
        if model is not None:
            model.model.unload_model()

    @contextlib.contextmanager
    def set_aside(self) -> Iterator[None]:
        """The card left to another model for a while: this one waits in the computer's memory
        (0.3 s there and back), and the transcriptions asked meanwhile wait for its return."""
        with self._turn:
            self._aside = True
            self._turn.wait_for(lambda: self._running == 0)
        try:
            if self._model is not None:
                self._model.model.unload_model(to_cpu=True)
            yield
        finally:
            with self._turn:
                try:
                    if self._closed:  # the service stopped meanwhile
                        self._free()
                    elif self._model is not None:
                        self._model.model.load_model()
                except Exception:
                    log.exception(
                        "Model %s not put back on the card: loaded again when needed", self.model_name
                    )
                    self._model, self.on_gpu = None, False
                self._aside = False
                self._turn.notify_all()

    @contextlib.contextmanager
    def _in_use(self) -> Iterator[None]:
        """The model loaded, and neither freed nor set aside meanwhile."""
        with self._turn:
            self._turn.wait_for(lambda: self._closed or not self._aside)
            if self._closed:
                raise SttError(f"Model {self.model_name} already closed")
            self._running += 1
        try:
            self.load()
            yield
        finally:
            with self._turn:
                self._running -= 1
                if self._closed and self._running == 0:
                    self._free()
                self._turn.notify_all()

    def _segments(self, audio: np.ndarray, prompt: str | None, beam_size: int, **options) -> list:
        """Whisper's segments for ``audio``."""
        with self._in_use():
            segments, _ = self._model.transcribe(
                audio,
                **{"language": self.language, **options},
                beam_size=beam_size,
                vad_filter=False,  # done upstream by the pipeline
                condition_on_previous_text=False,
                initial_prompt=prompt,
            )
            return list(segments)  # computed here, one by one

    def transcribe_brief(
        self, audio: np.ndarray, *, window_s: float = 30.0, details: dict | None = None
    ) -> str:
        """A few words, in one greedy pass without prompt (the commands without the name,
        wake/bare.py). Whisper computes a 30 s window however short the sound, nearly all of its
        time; a shorter ``window_s`` is that much quicker (15 s: 5 times on an RTX 2050) but
        hears a little less well, and may write the words several times. ``details`` receives
        the scores, as in :meth:`transcribe_words`."""
        if audio.size == 0:
            return ""
        import ctranslate2
        from faster_whisper.tokenizer import Tokenizer

        with self._in_use():
            model = self._model
            frames = round(window_s * 100)
            mel = model.feature_extractor(audio, padding=0)[:, :frames]
            mel = np.pad(mel, ((0, 0), (0, frames - mel.shape[1]))).astype(np.float32)
            tokenizer = Tokenizer(
                model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language=self.language
            )
            result = model.model.generate(
                model.model.encode(ctranslate2.StorageView.from_array(np.ascontiguousarray(mel[None]))),
                [[*tokenizer.sot_sequence, tokenizer.no_timestamps]],
                beam_size=1,
                max_length=BRIEF_TOKENS,
                return_scores=True,
                return_no_speech_prob=True,
            )[0]
            tokens = result.sequences_ids[0]
            text = tokenizer.decode(tokens).strip()
        if details is not None:
            details["avg_logprob"] = result.scores[0] * len(tokens) / (len(tokens) + 1)
            details["no_speech_prob"] = result.no_speech_prob
        return text

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        prompt: str | None = None,
        beam_size: int | None = None,
        language: str | None = None,
    ) -> str:
        """``beam_size`` overrides the configured one (1: greedy, for the name in standby), and
        ``language`` the user's (stt/speed.py's sentence)."""
        if audio.size == 0:
            return ""
        segments = self._segments(
            audio, prompt, beam_size or self.beam_size, language=language or self.language
        )
        return " ".join(seg.text.strip() for seg in segments).strip()

    def transcribe_scored(self, audio: np.ndarray, *, prompt: str | None = None) -> tuple[str, float]:
        """The text and Whisper's confidence in it: the lowest average log-probability of its
        segments (spoken answers: about -0.2 to -0.6; an answer invented on a noise, from the
        prompt: about -0.8)."""
        if audio.size == 0:
            return "", float("-inf")
        segments = self._segments(audio, prompt, self.beam_size)
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return text, min((seg.avg_logprob for seg in segments), default=float("-inf"))

    def transcribe_words(
        self, audio: np.ndarray, *, prompt: str | None = None, details: dict | None = None
    ) -> list[tuple[str, float, float]]:
        """The words with their times in ``audio`` (seconds), greedy search (the name's
        confirmation, wake/voice.py). ``details``, if given, receives Whisper's scores: each
        word's ``probabilities``, the lowest ``avg_logprob`` and highest ``no_speech_prob`` of
        the segments (the wake trace)."""
        if audio.size == 0:
            return []
        segments = self._segments(audio, prompt, 1, word_timestamps=True)
        if details is not None:
            details["probabilities"] = [w.probability for seg in segments for w in (seg.words or [])]
            details["avg_logprob"] = min((s.avg_logprob for s in segments), default=None)
            details["no_speech_prob"] = max((s.no_speech_prob for s in segments), default=None)
        return [(w.word, w.start, w.end) for seg in segments for w in (seg.words or [])]

    def stream_words(self, audio: np.ndarray, prompt: str | None = None) -> list[tuple[str, float, float]]:
        """The words of a streaming dictation's buffer with their times (dictation/stream.py):
        greedy search, decoded again hotter only on a repetition loop, not on a low confidence
        (a pass must stay short: spike 4.5)."""
        return [
            (w.word, w.start, w.end) for seg in self.stream_segments(audio, prompt) for w in seg.words or []
        ]

    def stream_segments(self, audio: np.ndarray, prompt: str | None = None) -> list:
        """Whisper's segments for :meth:`stream_words`, with their scores (``avg_logprob``,
        ``no_speech_prob``, ``compression_ratio``, ``temperature``, each word's
        ``probability``): for the diagnostics."""
        if audio.size == 0:
            return []
        return self._segments(
            audio,
            prompt,
            1,
            word_timestamps=True,
            temperature=(0.0, 0.4, 0.8),
            log_prob_threshold=None,
        )


def _is_missing_model(exc: Exception) -> bool:
    """True when loading failed only because the model is not in the local cache."""
    names = {type(e).__name__ for e in (exc, exc.__cause__, exc.__context__) if e is not None}
    return bool(names & {"LocalEntryNotFoundError", "EntryNotFoundError", "FileNotFoundError"}) or (
        "local_files_only" in str(exc) or "cannot find the requested files" in str(exc).lower()
    )
