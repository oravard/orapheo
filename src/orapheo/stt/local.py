"""Local transcription with faster-whisper (CTranslate2)."""

from __future__ import annotations

import logging

import numpy as np

from orapheo.stt.base import SttEngine, SttError

log = logging.getLogger(__name__)

# On a GPU, in order of preference: float16 where the card computes it (from Volta on, compute
# capability 7.0), else int8 weights computed in float32: a Pascal card (GTX 10xx) refuses
# float16, and float32 does not fit beside the display in 4 GB (34 s a sentence on a GTX 1050 Ti,
# 2 s in int8_float32).
GPU_COMPUTE_TYPES = ("float16", "int8_float32", "int8", "float32")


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
    from orapheo.stt.cuda_libs import missing_cuda_libs, preload_nvidia_libs

    try:
        preload_nvidia_libs()
        import ctranslate2

        if ctranslate2.get_cuda_device_count() == 0 or missing_cuda_libs():
            return False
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

    @property
    def label(self) -> str:
        return f"{self.name}/{self.model_name}"

    def _resolve_device(self) -> tuple[str, str]:
        device = self.device
        if device in ("auto", "cuda"):
            from orapheo.stt.cuda_libs import missing_cuda_libs, preload_nvidia_libs

            preload_nvidia_libs()
            import ctranslate2

            has_gpu = ctranslate2.get_cuda_device_count() > 0
            missing = missing_cuda_libs() if has_gpu else []
            if device == "cuda" and not has_gpu:
                raise SttError("CUDA requested but no usable GPU was found")
            if device == "cuda" and missing:
                raise SttError(f"CUDA requested but {', '.join(missing)} cannot be loaded")
            if missing:
                log.warning(
                    "NVIDIA GPU found but %s cannot be loaded (installed without the cuda option?): "
                    "transcribing on the processor",
                    ", ".join(missing),
                )
            device = "cuda" if has_gpu and not missing else "cpu"
        compute_type = self.compute_type
        if compute_type == "auto":
            compute_type = _gpu_compute_type() if device == "cuda" else "int8"
        return device, compute_type

    def load(self) -> None:
        if self._model is not None:
            return
        from faster_whisper import WhisperModel

        device, compute_type = self._resolve_device()
        log.info("Loading %s on %s (%s)", self.model_name, device, compute_type)
        try:
            try:  # cached model: no network access at all (offline, nothing disclosed)
                self._model = WhisperModel(
                    self.model_name, device=device, compute_type=compute_type, local_files_only=True
                )
            except Exception as cached_exc:
                if not _is_missing_model(cached_exc):
                    raise
                log.info("Model %s not cached: downloading it", self.model_name)
                self._model = WhisperModel(self.model_name, device=device, compute_type=compute_type)
        except Exception as exc:  # model download / CUDA init errors
            raise SttError(f"Could not load model {self.model_name}: {exc}") from exc
        self.on_gpu = device == "cuda"

    def transcribe(
        self, audio: np.ndarray, *, prompt: str | None = None, beam_size: int | None = None
    ) -> str:
        """``beam_size`` overrides the configured one (1: greedy, for the name in standby)."""
        if audio.size == 0:
            return ""
        self.load()
        segments, _ = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=beam_size or self.beam_size,
            vad_filter=False,  # done upstream by the pipeline
            condition_on_previous_text=False,
            initial_prompt=prompt,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()

    def transcribe_scored(self, audio: np.ndarray, *, prompt: str | None = None) -> tuple[str, float]:
        """The text and Whisper's confidence in it: the lowest average log-probability of its
        segments (spoken answers: about -0.2 to -0.6; an answer invented on a noise, from the
        prompt: about -0.8)."""
        if audio.size == 0:
            return "", float("-inf")
        self.load()
        segments, _ = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=prompt,
        )
        segments = list(segments)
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
        self.load()
        segments, _ = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=prompt,
            word_timestamps=True,
        )
        segments = list(segments)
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
        self.load()
        segments, _ = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=prompt,
            word_timestamps=True,
            temperature=(0.0, 0.4, 0.8),
            log_prob_threshold=None,
        )
        return list(segments)


def _is_missing_model(exc: Exception) -> bool:
    """True when loading failed only because the model is not in the local cache."""
    names = {type(e).__name__ for e in (exc, exc.__cause__, exc.__context__) if e is not None}
    return bool(names & {"LocalEntryNotFoundError", "EntryNotFoundError", "FileNotFoundError"}) or (
        "local_files_only" in str(exc) or "cannot find the requested files" in str(exc).lower()
    )
