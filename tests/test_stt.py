import json
import os
import sys
from pathlib import Path

import httpx
import numpy as np
import pytest

from aivoicecontrol.config import Config
from aivoicecontrol.stt import SttError, create_engine
from aivoicecontrol.stt.openai_compat import OpenAICompatEngine

CORPUS = Path(__file__).parent / "corpus"
SPEECH = np.zeros(16000, dtype=np.float32)


def engine_with(handler, **kw) -> OpenAICompatEngine:
    client = httpx.Client(base_url="https://api.test/v1", transport=httpx.MockTransport(handler))
    return OpenAICompatEngine(base_url="unused", api_key="k", model="whisper-x", client=client, **kw)


def test_openai_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        body = request.content
        seen["body"] = body
        return httpx.Response(200, json={"text": " bonjour virgule "})

    text = engine_with(handler).transcribe(SPEECH, prompt="bonjour virgule")
    assert text == "bonjour virgule"
    assert seen["url"] == "https://api.test/v1/audio/transcriptions"
    for part in (b'name="model"', b"whisper-x", b'name="language"', b"fr", b'name="prompt"', b"RIFF"):
        assert part in seen["body"]


def test_openai_empty_audio_makes_no_request():
    def handler(request):
        raise AssertionError("no request expected")

    assert engine_with(handler).transcribe(np.zeros(0, dtype=np.float32)) == ""


def test_openai_retries_on_rate_limit(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "1"})
        return httpx.Response(200, json={"text": "ok"})

    assert engine_with(handler).transcribe(SPEECH) == "ok"
    assert len(calls) == 3


def test_openai_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    eng = engine_with(lambda r: httpx.Response(429), max_retries=2)
    with pytest.raises(SttError, match="rate limit"):
        eng.transcribe(SPEECH)


def test_openai_http_error_is_stt_error():
    eng = engine_with(lambda r: httpx.Response(401, text="invalid key"))
    with pytest.raises(SttError, match="401"):
        eng.transcribe(SPEECH)


def test_factory_selects_engine():
    c = Config()
    assert create_engine(c).name == "local"
    c.stt.engine = "openai"
    assert create_engine(c).name == "openai"
    c.stt.engine = "nope"
    with pytest.raises(SttError):
        create_engine(c)


def _corpus_sample():
    wav = CORPUS / "audio" / "dict-01_take1.wav"
    if not wav.exists():
        pytest.skip("personal corpus recordings not available")
    from aivoicecontrol.audio import read_wav

    return read_wav(wav)


PROMPT = "bonjour virgule je vous écris point à la ligne merci point"


@pytest.mark.gpu
def test_local_engine_on_corpus():
    eng = create_engine(Config())
    text = eng.transcribe(_corpus_sample(), prompt=PROMPT)
    assert "virgule" in text and "interrogation" in text


@pytest.mark.cloud
def test_cloud_engine_on_corpus():
    key_file = Path(__file__).parent.parent / ".grock-api-key"
    if not key_file.exists():
        pytest.skip("no API key file")
    c = Config()
    c.stt.engine = "openai"
    c.stt.api_key_file = str(key_file)
    text = create_engine(c).transcribe(_corpus_sample(), prompt=PROMPT)
    assert "virgule" in text and "interrogation" in text


def test_corpus_file_is_valid():
    data = json.loads((CORPUS / "sentences.json").read_text(encoding="utf-8"))
    ids = [it["id"] for it in data["items"]]
    assert len(ids) == len(set(ids))
    for it in data["items"]:
        assert {"id", "category", "mode", "read", "expected"} <= it.keys()
        assert it["mode"] in ("dictee", "auto")


def test_missing_cached_model_is_recognized():
    from aivoicecontrol.stt.local import _is_missing_model

    class LocalEntryNotFoundError(Exception):
        pass

    assert _is_missing_model(LocalEntryNotFoundError("Cannot find an appropriate cached snapshot"))
    assert not _is_missing_model(RuntimeError("CUDA failed with error out of memory"))


@pytest.mark.parametrize(
    ("device", "gpus", "missing", "expected"),
    [
        ("auto", 1, [], "cuda"),
        ("auto", 0, [], "cpu"),
        # GPU and driver, but installed without the cuda option: processor, not a crash
        ("auto", 1, ["libcublas.so.12"], "cpu"),
        ("cpu", 1, [], "cpu"),
    ],
)
def test_local_engine_device(monkeypatch, device, gpus, missing, expected):
    import ctranslate2

    from aivoicecontrol.stt import cuda_libs
    from aivoicecontrol.stt.local import FasterWhisperEngine

    monkeypatch.setattr(cuda_libs, "preload_nvidia_libs", lambda: [])
    monkeypatch.setattr(cuda_libs, "missing_cuda_libs", lambda: missing)
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: gpus)
    assert FasterWhisperEngine(device=device)._resolve_device()[0] == expected


def test_local_engine_cuda_requested_without_libraries(monkeypatch):
    import ctranslate2

    from aivoicecontrol.stt import cuda_libs
    from aivoicecontrol.stt.local import FasterWhisperEngine

    monkeypatch.setattr(cuda_libs, "preload_nvidia_libs", lambda: [])
    monkeypatch.setattr(cuda_libs, "missing_cuda_libs", lambda: ["libcublas.so.12"])
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    with pytest.raises(SttError, match="libcublas"):
        FasterWhisperEngine(device="cuda")._resolve_device()


@pytest.mark.parametrize(
    "supported, expected",
    [
        ({"float32", "float16", "int8_float16", "int8", "int8_float32", "bfloat16"}, "float16"),
        ({"float32", "int8", "int8_float32"}, "int8_float32"),  # Pascal (GTX 1050 Ti): no float16
        ({"float32"}, "float32"),
    ],
)
def test_the_gpu_compute_type_is_one_the_card_supports(monkeypatch, supported, expected):
    import ctranslate2

    from aivoicecontrol.stt import cuda_libs
    from aivoicecontrol.stt.local import FasterWhisperEngine

    monkeypatch.setattr(cuda_libs, "preload_nvidia_libs", lambda: [])
    monkeypatch.setattr(cuda_libs, "missing_cuda_libs", lambda: [])
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda device: supported)
    assert FasterWhisperEngine(device="auto")._resolve_device() == ("cuda", expected)
    assert FasterWhisperEngine(device="cpu")._resolve_device() == ("cpu", "int8")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="CUDA libraries named for Linux")
def test_cuda_libs_are_loadable_in_the_dev_environment():
    from aivoicecontrol.stt import cuda_libs

    cuda_libs.preload_nvidia_libs()
    assert cuda_libs.missing_cuda_libs() == []  # dev environment: uv sync --extra cuda


def test_cuda_libs_are_preloaded_on_windows():
    from aivoicecontrol.stt import cuda_libs

    if sys.platform != "win32" or not cuda_libs._nvidia_dirs("bin"):
        pytest.skip("Windows with the cuda option (uv sync --extra cuda)")
    assert cuda_libs.preload_nvidia_libs() == ["cublasLt64_12.dll", "cublas64_12.dll"]
    assert cuda_libs.missing_cuda_libs() == []
    cuda_libs.preload_nvidia_libs()  # again: the folders are added once
    assert os.environ["PATH"].count(str(cuda_libs._nvidia_dirs("bin")[0])) == 1
