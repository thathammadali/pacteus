"""Text-to-speech: settings, text cleaning, local engine lifecycle (fake voice), cloud engines (fake vendor)."""
from __future__ import annotations

import io
import time
import wave

import pytest
from test_llm_providers import FakeVendor, api, vendor, SECRET  # noqa: F401  (fixtures)

from app.voice import tts


@pytest.fixture(autouse=True)
def _clean_local(tmp_path, monkeypatch):
    monkeypatch.setenv("PACTEUS_VOICE_DIR", str(tmp_path / "voices"))
    tts.LOCAL.unload()
    tts.LOCAL.state, tts.LOCAL.message = "idle", ""
    yield
    tts.LOCAL.unload()


def wav_info(data: bytes):
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()


class FakeVoice:
    loads = 0

    def __init__(self, name):
        FakeVoice.loads += 1
        self.spoken: list[str] = []

    def synthesize_wav(self, text, wav_file, syn_config=None):
        self.spoken.append(text)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        wav_file.writeframes(b"\x00\x01" * 2205)
        FakeVoice.last = (text, syn_config)


@pytest.fixture()
def fake_local(monkeypatch, tmp_path):
    FakeVoice.loads = 0
    d = tmp_path / "voices"
    d.mkdir()
    (d / "en_US-lessac-medium.onnx").write_bytes(b"x")
    (d / "en_US-lessac-medium.onnx.json").write_text("{}")
    monkeypatch.setattr(tts.LocalPiper, "installed", classmethod(lambda cls: True))
    monkeypatch.setattr(tts.LocalPiper, "_load", lambda self, name: FakeVoice(name))
    return FakeVoice


# -------------------------------------------------------------------------------- text cleaning
def test_clean_for_speech_strips_markdown_code_links_and_tags():
    raw = (
        "## Plan\n\nI added **two** tasks: `Call dentist` and [Core: Health] review.\n\n"
        "```python\nprint('x')\n```\n- first item\n- second item\nSee https://example.com/a?b=1 or [the docs](https://x.y)."
    )
    out = tts.clean_for_speech(raw, 600)
    assert "```" not in out and "print" not in out and "**" not in out and "`" not in out
    assert "https" not in out and "the docs" in out and "Health review" in out
    assert "Plan" in out and "first item" in out


def test_clean_for_speech_caps_at_a_sentence_boundary():
    text = "First sentence is here. " * 40
    out = tts.clean_for_speech(text, 120)
    assert len(out) <= 120 and out.endswith(".")
    assert tts.clean_for_speech("   ", 100) == ""
    assert tts.clean_for_speech("word " * 100, 50).endswith("…")


# -------------------------------------------------------------------------------- config
def test_defaults_and_update(api):
    cfg = api.get("/api/v1/tts/config").json()
    assert cfg["mode"] == "voice" and cfg["engine"] == "local" and cfg["model"] == "en_US-lessac-medium"
    assert {e["id"] for e in cfg["engines"]} == {"local", "openai", "gemini"}
    r = api.put("/api/v1/tts/config", json={"mode": "always", "engine": "openai", "voice": "nova", "speed": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "always" and body["voice"] == "nova" and body["speed"] == 2.0  # clamped
    assert api.put("/api/v1/tts/config", json={"mode": "sometimes"}).status_code == 400
    assert api.put("/api/v1/tts/config", json={"engine": "nope"}).status_code == 400
    api.put("/api/v1/tts/config", json={"engine": "local"})
    assert api.put("/api/v1/tts/config", json={"model": "not a voice"}).status_code == 400
    assert api.put("/api/v1/tts/config", json={"voice": "nova"}).status_code == 400  # local picks voice via model
    # the speech-to-text and AI-model settings are untouched
    assert api.get("/api/v1/stt/config").json()["engine"] == "local"


def test_status_never_imports_the_piper_libraries(api):
    import sys

    before = any(m.startswith("piper") for m in sys.modules)
    api.get("/api/v1/tts/config")
    api.get("/api/v1/tts/status")
    assert any(m.startswith("piper") for m in sys.modules) == before


# -------------------------------------------------------------------------------- local engine
def test_local_needs_download_first(api, monkeypatch):
    monkeypatch.setattr(tts.LocalPiper, "installed", classmethod(lambda cls: True))
    r = api.post("/api/v1/tts/speak", json={"text": "hello there"})
    assert r.status_code == 412 and "Download voice" in r.json()["detail"]


def test_local_not_installed_message(api, monkeypatch):
    monkeypatch.setattr(tts.LocalPiper, "installed", classmethod(lambda cls: False))
    r = api.post("/api/v1/tts/speak", json={"text": "hello there"})
    assert r.status_code == 501 and "piper-tts" in r.json()["detail"]


def test_local_speaks_cleaned_text_loads_once_and_unloads(api, fake_local):
    api.put("/api/v1/tts/config", json={"keep_loaded_s": 1, "speed": 1.25})
    r = api.post("/api/v1/tts/speak", json={"text": "**Hello** there, `friend`.\n\n```code```"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert wav_info(r.content)[:3] == (1, 2, 22050)
    text, syn = fake_local.last
    assert text == "Hello there, friend." and abs(syn.length_scale - 0.8) < 1e-6  # faster speech = shorter length
    assert api.post("/api/v1/tts/speak", json={"text": "again"}).status_code == 200
    assert fake_local.loads == 1
    assert api.get("/api/v1/tts/status").json()["loaded"] is True
    time.sleep(1.6)
    assert api.get("/api/v1/tts/status").json()["loaded"] is False


def test_nothing_to_say_is_204(api, fake_local):
    assert api.post("/api/v1/tts/speak", json={"text": "```only code```"}).status_code == 204


# -------------------------------------------------------------------------------- cloud engines
def test_openai_engine(api, vendor):
    vendor.good_key = SECRET
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET})
    api.put("/api/v1/tts/config", json={"engine": "openai", "voice": "nova", "speed": 1.2})
    r = api.post("/api/v1/tts/speak", json={"text": "Good morning, **Hammad**."})
    assert r.status_code == 200 and wav_info(r.content)[2] == 24000
    req = vendor.of("/v1/audio/speech")[0]
    assert req["body"] == {"model": "gpt-4o-mini-tts", "voice": "nova", "input": "Good morning, Hammad.",
                           "response_format": "wav", "speed": 1.2}
    assert req["headers"]["authorization"] == f"Bearer {SECRET}"


def test_openai_missing_or_bad_key(api, vendor):
    api.put("/api/v1/tts/config", json={"engine": "openai"})
    r = api.post("/api/v1/tts/speak", json={"text": "hi there"})
    assert r.status_code == 412 and "API key" in r.json()["detail"]
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": "wrong-key-123456"})
    r = api.post("/api/v1/tts/speak", json={"text": "hi there"})
    assert r.status_code == 502 and "rejected" in r.json()["detail"] and "wrong-key" not in r.text


def test_gemini_engine_wraps_raw_pcm_in_a_wav(api, vendor):
    vendor.good_key = SECRET
    api.put("/api/v1/llm/config", json={
        "provider": "gemini", "base_url": f"http://127.0.0.1:{vendor.port}/v1beta/openai", "api_key": SECRET})
    api.put("/api/v1/tts/config", json={"engine": "gemini"})
    r = api.post("/api/v1/tts/speak", json={"text": "Hello from Gemini"})
    assert r.status_code == 200
    assert wav_info(r.content) == (1, 2, 24000, 2400)
    body = vendor.of("/v1beta/models/gemini-2.5-flash-preview-tts:generateContent")[0]["body"]
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"


def test_unreachable_cloud_is_a_clean_error(api):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": "http://127.0.0.1:9/v1", "api_key": SECRET})
    api.put("/api/v1/tts/config", json={"engine": "openai"})
    r = api.post("/api/v1/tts/speak", json={"text": "hi there"})
    assert r.status_code == 502 and "Could not reach" in r.json()["detail"]
