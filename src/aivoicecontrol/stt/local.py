"""Local transcription with faster-whisper (CTranslate2)."""

from __future__ import annotations

import logging

import numpy as np

from aivoicecontrol.stt.base import SttEngine, SttError

log = logging.getLogger(__name__)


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

    def _resolve_device(self) -> tuple[str, str]:
        device = self.device
        if device in ("auto", "cuda"):
            from aivoicecontrol.stt.cuda_libs import preload_nvidia_libs

            preload_nvidia_libs()
            import ctranslate2

            has_gpu = ctranslate2.get_cuda_device_count() > 0
            if device == "cuda" and not has_gpu:
                raise SttError("CUDA requested but no usable GPU was found")
            device = "cuda" if has_gpu else "cpu"
        compute_type = self.compute_type
        if compute_type == "auto":
            compute_type = "float16" if device == "cuda" else "int8"
        return device, compute_type

    def load(self) -> None:
        if self._model is not None:
            return
        from faster_whisper import WhisperModel

        device, compute_type = self._resolve_device()
        log.info("Loading %s on %s (%s)", self.model_name, device, compute_type)
        try:
            self._model = WhisperModel(self.model_name, device=device, compute_type=compute_type)
        except Exception as exc:  # model download / CUDA init errors
            raise SttError(f"Could not load model {self.model_name}: {exc}") from exc

    def transcribe(self, audio: np.ndarray, *, prompt: str | None = None) -> str:
        if audio.size == 0:
            return ""
        self.load()
        segments, _ = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=False,  # done upstream by the pipeline
            condition_on_previous_text=False,
            initial_prompt=prompt,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
