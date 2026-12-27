"""What local transcription really gives on this computer, for the settings window: the graphics
card used or not, and the time a sentence takes with a model.

Only loading the model tells whether it fits in the card's memory, so a measurement does it for
real, then transcribes a sentence of 5 s (``speed_sample.wav``, read by Pocket TTS's voice
« estelle »: nobody's recording). The model of the running dictation leaves the card meanwhile:
the measured one gets the room it would have once chosen.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from orapheo.audio import SAMPLE_RATE, read_wav
from orapheo.stt.base import SttEngine, SttError
from orapheo.stt.gpu_state import SLOW_S, gpu_name, read_gpu_state
from orapheo.stt.local import LOADING, FasterWhisperEngine, Gpu, find_gpu

log = logging.getLogger(__name__)

SAMPLE = Path(__file__).with_name("speed_sample.wav")
SAMPLE_LANGUAGE = "fr"
QUICK_S, LONG_S = 1.0, 2.5  # the sample transcribed: at once under the first, a wait over the second
AGAIN_S = 3.0  # the first transcription also warms the model up: done twice when this short


@dataclass(frozen=True)
class Facts:
    """What is known without loading a model."""

    gpu: Gpu
    gpu_name: str | None
    downloaded: frozenset[str]  # models already on this computer


@dataclass(frozen=True)
class Speed:
    seconds: float
    audio_s: float
    on_gpu: bool
    held_back: bool = False  # the card is in its low-power state (gpu_state.py)


class TooBig(SttError):
    """The model does not fit in the graphics card's memory."""


def facts(models: list[str]) -> Facts:
    try:
        gpu = find_gpu()
    except Exception:  # CTranslate2 or the driver failing: no card for the transcription either
        log.exception("Graphics card not examined")
        gpu = Gpu(False)
    name = gpu_name() if gpu.present else None
    return Facts(gpu, name, frozenset(m for m in models if is_downloaded(m)))


def is_downloaded(model: str) -> bool:
    if Path(model).is_dir():
        return True
    from faster_whisper.utils import download_model

    try:
        return (Path(download_model(model, local_files_only=True)) / "model.bin").is_file()
    except Exception:  # not in the cache, or a name unknown to faster-whisper
        return False


def serves(engine: SttEngine | None, model: str, on_gpu: bool) -> bool:
    """The running dictation's ``engine`` already computes ``model`` there."""
    return (
        isinstance(engine, FasterWhisperEngine)
        and engine.loaded
        and engine.model_name == model
        and engine.on_gpu == on_gpu
    )


def measure(
    model: str,
    device: str,
    *,
    compute_type: str = "auto",
    beam_size: int = 5,
    running: SttEngine | None = None,
    on_download: Callable[[], None] = lambda: None,
) -> Speed:
    """The time ``model`` takes on ``device`` (as in the configuration). Downloads it if needed
    (``on_download`` called first). ``running``: the running dictation's engine."""
    engine = FasterWhisperEngine(
        model, language=SAMPLE_LANGUAGE, device=device, compute_type=compute_type, beam_size=beam_size
    )
    on_gpu = engine._resolve_device()[0] == "cuda"  # refused now, not after a download
    if serves(running, model, on_gpu):
        return _timed(running)
    if not is_downloaded(model):
        on_download()
        from faster_whisper.utils import download_model

        try:
            download_model(model)
        except Exception as exc:
            raise SttError(f"Could not download model {model}: {exc}") from exc
    shares = on_gpu and isinstance(running, FasterWhisperEngine) and running.on_gpu
    with LOADING:
        try:
            with running.set_aside() if shares else contextlib.nullcontext():
                return _loaded_and_timed(engine)
        except TooBig:
            if shares:  # what the failed load took is only given back when a model leaves the card
                with running.set_aside():
                    pass
            raise


def _loaded_and_timed(engine: FasterWhisperEngine) -> Speed:
    try:
        return load_and_time(engine)
    finally:
        engine.close()


def load_and_time(engine: FasterWhisperEngine) -> Speed:
    """The speed of ``engine``, left loaded; closed when it cannot work here."""
    try:
        engine.load()
        return _timed(engine)
    except Exception as exc:
        engine.close()
        if "out of memory" in str(exc).lower():
            raise TooBig(str(exc)) from None
        raise


def _timed(engine: FasterWhisperEngine) -> Speed:
    audio = read_wav(SAMPLE)
    best = float("inf")
    for _ in range(2):
        started = time.perf_counter()
        engine.transcribe(audio, language=SAMPLE_LANGUAGE)
        best = min(best, time.perf_counter() - started)
        if best > AGAIN_S:
            break
    state = read_gpu_state() if engine.on_gpu and best >= SLOW_S else None
    speed = Speed(best, audio.size / SAMPLE_RATE, engine.on_gpu, state is not None and state.held_back)
    log.info("Speed of %s: %s", engine.model_name, speed)
    return speed
