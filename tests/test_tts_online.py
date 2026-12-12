"""Online voices (Azure Speech) with a fake server, and the local voice taking over."""

import os
import threading

import httpx
import numpy as np
import pytest

from aivoicecontrol.config import Config, resolve_tts_api_key, store_tts_api_key
from aivoicecontrol.tts import create_engine, unavailable, voices
from aivoicecontrol.tts.azure import AzureEngine, OnlineVoiceError, is_azure_voice, ssml
from aivoicecontrol.tts.fallback import FallbackEngine
from aivoicecontrol.tts.pocket import PocketEngine

VOICE = "fr-FR-DeniseNeural"


def pcm(*values: int) -> bytes:
    return np.array(values, dtype="<i2").tobytes()


def azure(handler, voice: str = VOICE) -> AzureEngine:
    return AzureEngine(
        voice=voice, region="francecentral", key="secret", transport=httpx.MockTransport(handler)
    )


def collect(engine, text: str = "Bonjour.") -> np.ndarray:
    chunks = list(engine.stream(text, threading.Event()))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


class Local:
    """A local voice: a constant tone."""

    label = "Local"
    sample_rate = 24000

    def __init__(self) -> None:
        self.loaded = threading.Event()
        self.texts: list[str] = []

    def load(self) -> None:
        self.loaded.set()

    def stream(self, text, stop):
        self.texts.append(text)
        yield np.full(10, 0.5, dtype=np.float32)


def test_voice_names():
    assert is_azure_voice("fr-FR-DeniseNeural")
    assert is_azure_voice("fr-FR-VivienneMultilingualNeural")
    assert not is_azure_voice("estelle")


def test_ssml_escapes_the_text():
    body = ssml("Tom & Jerry <3", VOICE).decode()
    assert 'xml:lang="fr-FR"' in body
    assert '<voice name="fr-FR-DeniseNeural">Tom &amp; Jerry &lt;3</voice>' in body


def test_stream_posts_ssml_and_decodes_pcm_split_anywhere():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = request.content.decode()
        data = pcm(0, 16384, -32768, 32767)
        # an odd split: a sample cut in two between network packets
        return httpx.Response(200, stream=httpx.ByteStream(data), headers={"content-type": "audio/x-pcm"})

    engine = azure(handler)
    audio = collect(engine, "Il est midi.")
    assert seen["url"] == "https://francecentral.tts.speech.microsoft.com/cognitiveservices/v1"
    assert seen["headers"]["Ocp-Apim-Subscription-Key"] == "secret"
    assert seen["headers"]["X-Microsoft-OutputFormat"] == "raw-24khz-16bit-mono-pcm"
    assert ">Il est midi.</voice>" in seen["body"]
    np.testing.assert_allclose(audio, [0, 0.5, -1, 32767 / 32768])


def test_odd_chunks_are_joined():
    class Odd(httpx.SyncByteStream):
        def __iter__(self):
            data = pcm(1000, 2000, 3000)
            yield data[:3]
            yield data[3:]

    engine = azure(lambda request: httpx.Response(200, stream=Odd()))
    np.testing.assert_allclose(collect(engine) * 32768, [1000, 2000, 3000])


@pytest.mark.parametrize(("status", "pause"), [(429, 60), (401, 3600), (500, 30)])
def test_errors_tell_how_long_to_leave_the_voice_alone(status, pause):
    engine = azure(lambda request: httpx.Response(status, text="non"))
    with pytest.raises(OnlineVoiceError) as error:
        collect(engine)
    assert error.value.pause_s == pause


def test_network_failure_is_an_online_voice_error():
    def handler(request):
        raise httpx.ConnectError("pas de réseau")

    with pytest.raises(OnlineVoiceError, match="injoignable"):
        collect(azure(handler))


def test_load_checks_the_voice_with_the_list():
    def handler(request):
        assert request.url.path == "/cognitiveservices/voices/list"
        return httpx.Response(200, json=[{"ShortName": "fr-FR-HenriNeural"}])

    azure(lambda r: handler(r), voice="fr-FR-HenriNeural").load()
    with pytest.raises(OnlineVoiceError, match="inconnue"):
        azure(handler).load()


def test_missing_key_or_region():
    with pytest.raises(OnlineVoiceError, match="clé"):
        AzureEngine(voice=VOICE, region="francecentral", key=None).check()
    with pytest.raises(OnlineVoiceError, match="région"):
        AzureEngine(voice=VOICE, region="", key="k").check()


def test_fallback_reads_when_the_online_voice_fails_then_leaves_it_alone():
    now = [0.0]
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/list"):
            return httpx.Response(200, json=[{"ShortName": VOICE}])
        return httpx.Response(429)

    local = Local()
    engine = FallbackEngine(azure(handler), local, clock=lambda: now[0])
    engine.load()
    assert local.loaded.wait(1)
    np.testing.assert_allclose(collect(engine, "Un."), 0.5)  # read by the local voice
    assert "quota" in engine.problem
    collect(engine, "Deux.")  # within the pause: Azure not asked
    assert calls.count("/cognitiveservices/v1") == 1
    assert local.texts == ["Un.", "Deux."]
    now[0] = 61
    collect(engine, "Trois.")  # asked again after the pause
    assert calls.count("/cognitiveservices/v1") == 2


def test_fallback_not_used_when_the_online_voice_speaks():
    local = Local()
    engine = FallbackEngine(azure(lambda r: httpx.Response(200, content=pcm(100, 200))), local)
    assert len(collect(engine)) == 2
    assert local.texts == []
    assert engine.problem == ""


def test_cut_in_the_middle_is_not_read_twice():
    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield pcm(100, 200)
            raise httpx.ReadError("coupé")

    local = Local()
    engine = FallbackEngine(azure(lambda r: httpx.Response(200, stream=Broken())), local)
    assert len(collect(engine)) == 2
    assert local.texts == []
    assert "injoignable" in engine.problem


def test_offline_at_start_still_speaks_with_the_local_voice():
    def handler(request):
        raise httpx.ConnectError("pas de réseau")

    local = Local()
    engine = FallbackEngine(azure(handler), local)
    engine.load()  # no exception: the local voice reads
    np.testing.assert_allclose(collect(engine), 0.5)


def test_wrong_settings_without_local_voice_fail_to_load():
    engine = FallbackEngine(AzureEngine(voice=VOICE, region="francecentral", key=None), None)
    with pytest.raises(OnlineVoiceError):
        engine.load()


def test_local_voice_resampled():
    class Slow(Local):
        sample_rate = 12000

    engine = FallbackEngine(azure(lambda r: httpx.Response(500)), Slow())
    engine.load()
    assert len(collect(engine)) == 20


# --- configuration ---------------------------------------------------------------------------


def test_key_stored_and_read(tmp_path, monkeypatch):
    monkeypatch.delenv("AIVC_TTS_API_KEY", raising=False)
    config = Config()
    config.tts.api_key_file = str(tmp_path / "tts-api-key")
    store_tts_api_key(config.tts, " abc \n")
    assert resolve_tts_api_key(config.tts) == "abc"
    assert os.name == "nt" or (tmp_path / "tts-api-key").stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("AIVC_TTS_API_KEY", "env")
    assert resolve_tts_api_key(config.tts) == "env"


def test_engine_chosen_by_the_voice(tmp_path, monkeypatch):
    monkeypatch.setenv("AIVC_TTS_API_KEY", "k")
    config = Config()
    assert isinstance(create_engine(config), PocketEngine)
    config.tts.voice = VOICE
    config.tts.azure_region = "westeurope"
    engine = create_engine(config)
    assert isinstance(engine, FallbackEngine)
    assert engine.primary.region == "westeurope" and engine.primary.key == "k"


def test_azure_voices_offered_once_set_up(monkeypatch):
    monkeypatch.delenv("AIVC_TTS_API_KEY", raising=False)
    config = Config()
    assert VOICE not in voices(config)
    assert VOICE in voices(None)  # the settings window: to set them up
    config.tts.azure_region = "francecentral"
    monkeypatch.setenv("AIVC_TTS_API_KEY", "k")
    assert voices(config)[VOICE].startswith("Denise")


def test_unavailable(monkeypatch):
    monkeypatch.delenv("AIVC_TTS_API_KEY", raising=False)
    monkeypatch.setattr("aivoicecontrol.tts.pocket.available", lambda: False)
    config = Config()
    assert "non installée" in unavailable(config)
    config.tts.voice = VOICE
    assert "non réglée" in unavailable(config)
    config.tts.azure_region = "francecentral"
    monkeypatch.setenv("AIVC_TTS_API_KEY", "k")
    assert unavailable(config) == ""
