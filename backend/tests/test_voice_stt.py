"""Voice input: settings, WAV validation, local engine lifecycle (fake model), cloud engines (fake vendor)."""
from __future__ import annotations

import io
import math
import struct
import time
import wave

import pytest
from test_llm_providers import FakeVendor, api, vendor, SECRET  # noqa: F401  (fixtures)

from app.agent.providers import registry
from app.voice import stt


def make_wav(seconds: float = 1.0, rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) * channels for i in range(n)))
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _clean_local():
    stt.LOCAL.unload()
    stt.LOCAL.state, stt.LOCAL.message = "idle", ""
    yield
    stt.LOCAL.unload()


class FakeModel:
    loads = 0

    def __init__(self, *a, **k):
        FakeModel.loads += 1
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append((len(audio), kw))

        class Seg:
            text = "  hello there "

        return iter([Seg(), Seg()]), None


@pytest.fixture()
def fake_local(monkeypatch):
    FakeModel.loads = 0
    monkeypatch.setattr(stt.LocalWhisper, "installed", staticmethod(lambda: True))
    monkeypatch.setattr(stt.LocalWhisper, "_downloaded", staticmethod(lambda name: True))
    monkeypatch.setattr(stt.LocalWhisper, "_create", lambda self, name: FakeModel(name))
    return FakeModel


# -------------------------------------------------------------------------------- config
def test_defaults_and_catalog(api):
    cfg = api.get("/api/v1/stt/config").json()
    assert cfg["engine"] == "local" and cfg["model"] == "base" and cfg["language"] == ""
    assert {e["id"] for e in cfg["engines"]} == {"local", "openai", "gemini"}
    assert cfg["keep_loaded_s"] == 60 and cfg["silence_ms"] == 1800


def test_update_validates_and_persists_without_touching_llm_config(api):
    api.put("/api/v1/llm/config", json={"provider": "openai", "api_key": SECRET})
    r = api.put("/api/v1/stt/config", json={"engine": "openai", "model": "whisper-1", "language": "ur", "silence_ms": 2500})
    assert r.status_code == 200 and r.json()["engine"] == "openai" and r.json()["model"] == "whisper-1"
    assert api.get("/api/v1/llm/config").json()["provider"] == "openai"  # the vendor choice and key survived
    assert api.get("/api/v1/llm/config").json()["providers"]["openai"]["has_key"] is True
    assert api.get("/api/v1/stt/config").json()["language"] == "ur"
    assert api.put("/api/v1/stt/config", json={"engine": "nope"}).status_code == 400
    assert api.put("/api/v1/stt/config", json={"language": "e n!"}).status_code == 400
    assert api.put("/api/v1/stt/config", json={"silence_ms": 5}).json()["silence_ms"] == 600  # clamped
    # per-engine model is remembered
    api.put("/api/v1/stt/config", json={"engine": "local"})
    assert api.get("/api/v1/stt/config").json()["model"] == "base"
    assert SECRET not in api.get("/api/v1/stt/config").text


# -------------------------------------------------------------------------------- audio validation
def test_wav_validation(api):
    assert api.post("/api/v1/stt/transcribe", content=b"").status_code == 400
    assert api.post("/api/v1/stt/transcribe", content=b"not a wav").status_code == 415
    assert api.post("/api/v1/stt/transcribe", content=b"x" * (stt.MAX_AUDIO_BYTES + 1)).status_code == 413
    r = api.post("/api/v1/stt/transcribe", content=make_wav(0.1))  # too short: empty result, no engine needed
    assert r.status_code == 200 and r.json()["text"] == ""


# -------------------------------------------------------------------------------- local engine
def test_local_needs_download_first(api, monkeypatch):
    monkeypatch.setattr(stt.LocalWhisper, "installed", staticmethod(lambda: True))
    monkeypatch.setattr(stt.LocalWhisper, "_downloaded", staticmethod(lambda name: False))
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 412 and "Download model" in r.json()["detail"]


def test_local_not_installed_message(api, monkeypatch):
    monkeypatch.setattr(stt.LocalWhisper, "installed", staticmethod(lambda: False))
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 501 and "faster-whisper" in r.json()["detail"]


def test_local_transcribes_loads_once_and_unloads(api, fake_local):
    api.put("/api/v1/stt/config", json={"keep_loaded_s": 1, "language": "en"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav(1.0, rate=48000))
    assert r.status_code == 200
    body = r.json()
    assert body["text"] == "hello there hello there" and body["engine"] == "local" and body["model"] == "base"
    assert fake_local.loads == 1
    assert api.post("/api/v1/stt/transcribe", content=make_wav()).status_code == 200
    assert fake_local.loads == 1  # reused while warm
    assert api.get("/api/v1/stt/status").json()["loaded"] is True
    time.sleep(1.6)  # idle timer fires
    assert api.get("/api/v1/stt/status").json()["loaded"] is False
    api.post("/api/v1/stt/transcribe", content=make_wav())
    assert fake_local.loads == 2  # reloaded on demand


def test_local_resamples_to_16k_and_uses_cheap_decoding(api, fake_local):
    api.put("/api/v1/stt/config", json={"keep_loaded_s": 0})
    seen = {}
    orig = FakeModel.transcribe

    def spy(self, audio, **kw):
        seen["n"], seen["kw"] = len(audio), kw
        return orig(self, audio, **kw)

    FakeModel.transcribe = spy
    try:
        api.post("/api/v1/stt/transcribe", content=make_wav(1.0, rate=48000))
    finally:
        FakeModel.transcribe = orig
    assert abs(seen["n"] - 16000) <= 1
    assert seen["kw"]["beam_size"] == 1 and seen["kw"]["vad_filter"] is True and seen["kw"]["language"] is None
    assert api.get("/api/v1/stt/status").json()["loaded"] is False  # keep_loaded_s=0 -> unloaded right away


def test_status_never_imports_the_inference_libraries(api):
    import sys

    before = "ctranslate2" in sys.modules
    api.get("/api/v1/stt/config")
    api.get("/api/v1/stt/status")
    assert ("ctranslate2" in sys.modules) == before


# -------------------------------------------------------------------------------- cloud engines
def test_openai_engine_uses_saved_key_and_endpoint(api, vendor):
    vendor.good_key = SECRET
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET})
    api.put("/api/v1/stt/config", json={"engine": "openai", "language": "en-US"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 200 and r.json()["text"] == vendor.transcript and r.json()["engine"] == "openai"
    req = vendor.of("/v1/audio/transcriptions")[0]
    assert req["headers"]["authorization"] == f"Bearer {SECRET}"
    assert b'name="model"' in req["raw"] and b"gpt-4o-mini-transcribe" in req["raw"] and b"RIFF" in req["raw"]
    assert b'name="language"' in req["raw"] and b"\r\n\r\nen\r\n" in req["raw"]  # region stripped


def test_openai_without_key_or_with_bad_key(api, vendor):
    api.put("/api/v1/stt/config", json={"engine": "openai"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 412 and "API key" in r.json()["detail"]
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": "wrong-key-123456"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 502 and "rejected" in r.json()["detail"] and "wrong-key" not in r.text


def test_gemini_engine_sends_inline_audio_natively(api, vendor):
    vendor.good_key = SECRET
    api.put("/api/v1/llm/config", json={
        "provider": "gemini", "base_url": f"http://127.0.0.1:{vendor.port}/v1beta/openai", "api_key": SECRET})
    api.put("/api/v1/stt/config", json={"engine": "gemini"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 200 and r.json()["text"] == vendor.transcript
    req = vendor.of("/v1beta/models/gemini-2.5-flash:generateContent")[0]
    part = req["body"]["contents"][0]["parts"][1]["inline_data"]
    assert part["mime_type"] == "audio/wav" and len(part["data"]) > 100
    assert req["headers"]["x-goog-api-key"] == SECRET


def test_unreachable_cloud_is_a_clean_error(api):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": "http://127.0.0.1:9/v1", "api_key": SECRET})
    api.put("/api/v1/stt/config", json={"engine": "openai"})
    r = api.post("/api/v1/stt/transcribe", content=make_wav())
    assert r.status_code == 502 and "Could not reach" in r.json()["detail"]
