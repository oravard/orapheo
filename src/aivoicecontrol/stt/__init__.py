"""Speech-to-text engines."""

from __future__ import annotations

from aivoicecontrol.config import Config, resolve_api_key
from aivoicecontrol.stt.base import SttEngine, SttError

__all__ = ["SttEngine", "SttError", "create_engine"]


def create_engine(config: Config) -> SttEngine:
    """Build the engine selected in the configuration (not loaded yet)."""
    stt = config.stt
    if stt.engine == "local":
        from aivoicecontrol.stt.local import FasterWhisperEngine

        return FasterWhisperEngine(
            stt.model,
            language=config.language,
            device=stt.device,
            compute_type=stt.compute_type,
            beam_size=stt.beam_size,
        )
    if stt.engine == "openai":
        from aivoicecontrol.stt.openai_compat import OpenAICompatEngine

        return OpenAICompatEngine(
            base_url=stt.api_base_url,
            api_key=resolve_api_key(stt),
            model=stt.api_model,
            language=config.language,
        )
    raise SttError(f"Unknown STT engine: {stt.engine!r}")
