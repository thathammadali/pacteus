"""Model-vendor selection: catalog, secret handling, live switching, vendor-specific requests, connection reuse."""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.agent.providers import registry, transport
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.config import settings
from app.infrastructure import db as db_mod
from app.infrastructure.models import ActionAudit
from app.main import create_app

SECRET = "sk-test-SUPERSECRET-0123456789"


# --------------------------------------------------------------------------- a fake vendor (OpenAI wire format)
class FakeVendor:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.good_key = SECRET
        self.embedding_dim = 768
        self.reply = "ok"
        self.models_payload: dict | None = None  # replaces the /v1/models answer when set
        self.replies: list[str] = []  # scripted answers, used first-in-first-out before `reply`
        self.transcript = "remind me to call the dentist"
        app = FastAPI()

        def _record(request: Request, body: dict | None) -> None:
            self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": body})

        def _authorized(request: Request) -> bool:
            auth = request.headers.get("authorization", "")
            return auth == f"Bearer {self.good_key}" or request.headers.get("x-api-key") == self.good_key

        @app.get("/v1/models")
        async def models(request: Request):
            _record(request, None)
            if not _authorized(request):
                return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
            if self.models_payload is not None:
                return self.models_payload
            return {"data": [{"id": "gpt-x-mini"}, {"id": "gpt-x"}, {"id": "text-embedding-3-small"}, {"id": "whisper-1"}]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request):
            body = await request.json()
            _record(request, body)
            if not _authorized(request):
                return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
            if getattr(self, "reject_response_format", None) and body.get("response_format", {}).get("type") in self.reject_response_format:
                return JSONResponse({"error": {"message": "'response_format.type' is not supported"}}, status_code=400)
            return {
                "id": "c1", "object": "chat.completion", "created": 0, "model": body.get("model", "m"),
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": self.replies.pop(0) if self.replies else self.reply}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            }

        @app.post("/v1/embeddings")
        async def embeddings(request: Request):
            body = await request.json()
            _record(request, body)
            inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
            return {"data": [{"index": i, "embedding": [0.1] * self.embedding_dim} for i, _ in enumerate(inputs)]}

        @app.post("/v1/audio/transcriptions")
        async def transcriptions(request: Request):
            raw = await request.body()
            self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": None, "raw": raw})
            if not _authorized(request):
                return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
            return {"text": self.transcript}

        @app.post("/v1/audio/speech")
        async def speech(request: Request):
            body = await request.json()
            self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": body})
            if not _authorized(request):
                return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
            import io as _io
            import wave as _wave

            buf = _io.BytesIO()
            with _wave.open(buf, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\x00\x01" * 2400)
            from fastapi.responses import Response as _R

            return _R(content=buf.getvalue(), media_type="audio/wav")

        @app.post("/v1beta/models/{model}:generateContent")
        async def gemini_generate(model: str, request: Request):
            body = await request.json()
            self.requests.append({"path": request.url.path, "headers": dict(request.headers), "body": body})
            if request.headers.get("x-goog-api-key") != self.good_key:
                return JSONResponse({"error": {"message": "bad key"}}, status_code=403)
            if "AUDIO" in (body.get("generationConfig") or {}).get("responseModalities", []):
                import base64 as _b64

                pcm = b"\x01\x02" * 2400  # 0.1 s of 24 kHz 16-bit audio
                return {"candidates": [{"content": {"parts": [{"inlineData": {
                    "mimeType": "audio/L16;codec=pcm;rate=24000", "data": _b64.b64encode(pcm).decode()}}]}}]}
            return {"candidates": [{"content": {"parts": [{"text": self.transcript}]}}]}

        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def start(self) -> None:
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return
            time.sleep(0.05)
        raise RuntimeError("fake vendor did not start")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def of(self, path: str) -> list[dict]:
        return [r for r in self.requests if r["path"] == path]


@pytest.fixture()
def vendor():
    v = FakeVendor()
    v.start()
    yield v
    v.stop()


@pytest.fixture()
def api(db_session, _pg_test_engine, monkeypatch):
    factory = sessionmaker(bind=_pg_test_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    monkeypatch.setattr(settings, "api_token", None)
    monkeypatch.setattr(settings, "enable_background_loops", False)
    for name in ("openai_api_key", "anthropic_api_key", "gemini_api_key", "mistral_api_key", "openrouter_api_key", "groq_api_key", "llm_backend"):
        monkeypatch.setattr(settings, name, None)
    registry.reset_runtime_for_tests()
    transport._async_clients.clear()
    app = create_app()

    def _get_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[db_mod.get_db] = _get_db
    yield TestClient(app)
    registry.reset_runtime_for_tests()


# --------------------------------------------------------------------------- catalog + config
def test_catalog_lists_the_eight_vendors(api):
    ids = [p["id"] for p in api.get("/api/v1/llm/providers").json()]
    assert ids == ["lmstudio", "ollama", "openai", "anthropic", "gemini", "mistral", "openrouter", "groq"]
    kinds = {p["id"]: p["kind"] for p in api.get("/api/v1/llm/providers").json()}
    assert kinds["lmstudio"] == kinds["ollama"] == "local" and kinds["openai"] == "cloud"


def test_default_is_lmstudio_and_old_env_still_applies(api, monkeypatch):
    cfg = api.get("/api/v1/llm/config").json()
    assert cfg["provider"] == "lmstudio" and cfg["model"] == settings.llm_model
    assert cfg["providers"]["lmstudio"]["base_url"] == settings.llm_base_url.rstrip("/")
    assert all(not p["has_key"] for p in cfg["providers"].values())


def test_keys_are_write_only_everywhere(api, db_session):
    r = api.put("/api/v1/llm/config", json={"provider": "openai", "api_key": SECRET, "model": "gpt-x-mini"})
    assert r.status_code == 200
    body = r.json()
    assert body["provider"] == "openai" and body["model"] == "gpt-x-mini"
    assert body["providers"]["openai"]["has_key"] is True
    assert body["providers"]["openai"]["key_source"] == "saved"
    assert SECRET not in r.text and SECRET not in api.get("/api/v1/llm/config").text
    # audit trail records that a key was set, not the key
    audits = [a for a in db_session.query(ActionAudit).filter(ActionAudit.action == "llm.config_updated").all()]
    assert audits and SECRET not in json.dumps([a.details for a in audits])
    # health and exports must not contain it either
    assert SECRET not in api.get("/api/v1/health").text
    exported = api.post("/api/v1/export", json={}).text if api.post("/api/v1/export", json={}).status_code < 400 else ""
    assert SECRET not in exported


def test_switch_applies_live_and_keeps_per_vendor_choices(api):
    api.put("/api/v1/llm/config", json={"provider": "ollama", "model": "llama-x"})
    assert registry.get_runtime().provider == "ollama" and registry.get_runtime().model == "llama-x"
    assert registry.get_runtime().base_url == "http://localhost:11434/v1"
    api.put("/api/v1/llm/config", json={"provider": "lmstudio"})
    assert registry.get_runtime().provider == "lmstudio"
    api.put("/api/v1/llm/config", json={"provider": "ollama"})
    assert registry.get_runtime().model == "llama-x"  # remembered


def test_environment_key_wins_over_saved(api, monkeypatch):
    api.put("/api/v1/llm/config", json={"provider": "anthropic", "api_key": "saved-key-aaaa"})
    monkeypatch.setattr(settings, "anthropic_api_key", "env-key-bbbb")
    view = api.get("/api/v1/llm/config").json()["providers"]["anthropic"]
    assert view["key_source"] == "env" and view["key_hint"] == "…bbbb"


def test_clearing_a_key(api):
    api.put("/api/v1/llm/config", json={"provider": "mistral", "api_key": "k-12345678"})
    out = api.put("/api/v1/llm/config", json={"provider": "mistral", "api_key": ""}).json()
    assert out["providers"]["mistral"]["has_key"] is False


@pytest.mark.parametrize("payload", [
    {"provider": "skynet"},
    {"provider": "openai", "base_url": "ftp://nope"},
    {"embedding_provider": "mistral"},
    {"embedding_provider": "anthropic"},
])
def test_invalid_config_is_rejected(api, payload):
    assert api.put("/api/v1/llm/config", json=payload).status_code == 400


def test_embedding_choice_auto_is_the_builtin_engine_for_every_chat_vendor(api):
    """Memory search must not depend on the chat vendor or on LM Studio being up."""
    for vendor_id in ("anthropic", "mistral", "openrouter", "groq", "gemini", "openai", "ollama", "lmstudio"):
        api.put("/api/v1/llm/config", json={"provider": vendor_id})
        rt = registry.get_runtime()
        assert rt.embedding_provider == "builtin" and rt.embedding_base_url == "" and rt.embedding_api_key == ""
    api.put("/api/v1/llm/config", json={"embedding_provider": "gemini"})  # explicit vendor choice still works
    assert registry.get_runtime().embedding_provider == "gemini"
    api.put("/api/v1/llm/config", json={"embedding_provider": "off"})
    assert registry.get_runtime().embedding_provider is None


# --------------------------------------------------------------------------- connection test
def test_connection_test_lists_models_and_reports_bad_keys(api, vendor):
    ok = api.post("/api/v1/llm/test", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-x-mini"}).json()
    assert ok["ok"] and ok["models"] == ["gpt-x", "gpt-x-mini"] and ok["embedding_models"] == ["text-embedding-3-small"]
    assert ok["model_found"] is True
    bad = api.post("/api/v1/llm/test", json={"provider": "openai", "base_url": vendor.base, "api_key": "wrong"}).json()
    assert bad["ok"] is False and "rejected" in bad["error"]
    missing = api.post("/api/v1/llm/test", json={"provider": "gemini"}).json()
    assert missing["ok"] is False and "API key" in missing["error"]
    unreachable = api.post("/api/v1/llm/test", json={"provider": "lmstudio", "base_url": "http://127.0.0.1:9"}).json()
    assert unreachable["ok"] is False and unreachable["error"]


def test_test_endpoint_does_not_save_the_key(api, vendor):
    api.post("/api/v1/llm/test", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET})
    assert api.get("/api/v1/llm/config").json()["providers"]["openai"]["has_key"] is False


def test_anthropic_model_listing_uses_native_headers(api, vendor):
    api.post("/api/v1/llm/test", json={"provider": "anthropic", "base_url": vendor.base, "api_key": SECRET})
    h = vendor.of("/v1/models")[-1]["headers"]
    assert h.get("x-api-key") == SECRET and h.get("anthropic-version")


def test_deep_test_sends_one_tiny_completion(api, vendor):
    out = api.post("/api/v1/llm/test", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-x-mini", "deep": True}).json()
    assert out["ok"] and out["completion_ok"] and out["tokens"] == 4
    body = vendor.of("/v1/chat/completions")[-1]["body"]
    assert body["model"] == "gpt-x-mini"


# --------------------------------------------------------------------------- what actually goes on the wire
def _call_text(provider: PydanticAIProvider) -> None:
    asyncio.run(provider.complete_text(system_prompt="s", user_prompt="u"))


def test_cloud_vendors_get_only_portable_parameters(api, vendor):
    api.put("/api/v1/llm/config", json={"provider": "mistral", "base_url": vendor.base, "api_key": SECRET, "model": "m-small"})
    _call_text(PydanticAIProvider())
    req = vendor.of("/v1/chat/completions")[-1]
    body = req["body"]
    assert req["headers"]["authorization"] == f"Bearer {SECRET}"
    assert body["model"] == "m-small" and "temperature" in body and "max_tokens" in body
    assert "max_completion_tokens" not in body  # Mistral/Anthropic/Gemini/local servers use the classic field
    for local_only in ("top_k", "presence_penalty", "reasoning_effort", "top_p"):
        assert local_only not in body, local_only


def test_openai_itself_uses_max_completion_tokens(api, vendor):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-x"})
    _call_text(PydanticAIProvider())
    body = vendor.of("/v1/chat/completions")[-1]["body"]
    assert "max_completion_tokens" in body and "top_k" not in body and "presence_penalty" not in body


def test_local_vendors_keep_tuned_sampling(api, vendor):
    vendor.good_key = registry.LOCAL_PLACEHOLDER_KEY  # local servers get a placeholder key
    api.put("/api/v1/llm/config", json={"provider": "ollama", "base_url": vendor.base, "model": "llama-x"})
    _call_text(PydanticAIProvider())
    body = vendor.of("/v1/chat/completions")[-1]["body"]
    assert body["top_p"] is not None and "top_k" in body and "reasoning_effort" in body


def test_switching_vendor_takes_effect_on_the_next_call_without_restart(api, vendor):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "first"})
    _call_text(PydanticAIProvider())
    api.put("/api/v1/llm/config", json={"provider": "openai", "model": "second"})
    _call_text(PydanticAIProvider())
    models = [r["body"]["model"] for r in vendor.of("/v1/chat/completions")]
    assert models == ["first", "second"]


def test_http_connections_are_pooled_not_rebuilt_per_call(api, vendor):
    from app.agent.providers import pydantic_ai_provider as pap

    pap._MODEL_CACHE.clear()

    async def run():
        api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "m"})
        for _ in range(5):
            await PydanticAIProvider().complete_text(system_prompt="s", user_prompt="u")
        return len(transport._async_clients), len(pap._MODEL_CACHE)

    clients, models = asyncio.run(run())
    assert clients == 1 and models == 1


# --------------------------------------------------------------------------- embeddings
def test_embeddings_request_asks_for_768_dimensions_and_validates(api, vendor):
    from app.memory import service as mem

    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "embedding_provider": "openai"})
    mem._fetch_embedding_cached.cache_clear(); mem._embed_backoff_until = 0.0
    vec = mem.embed_text("hello")
    assert vec is not None and len(vec) == 768
    assert vendor.of("/v1/embeddings")[-1]["body"]["dimensions"] == 768

    vendor.embedding_dim = 1024  # a vendor/model that cannot produce 768-d vectors
    mem._fetch_embedding_cached.cache_clear(); mem._embed_backoff_until = 0.0
    assert mem.embed_text("another") is None
    assert "768" in (mem.get_last_embedding_error() or "")


def test_embeddings_off_makes_no_network_calls_and_failures_back_off(api, vendor):
    from app.memory import service as mem

    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "embedding_provider": "off"})
    before = len(vendor.requests)
    assert mem.embed_text("x") is None and len(vendor.requests) == before

    api.put("/api/v1/llm/config", json={"embedding_provider": "lmstudio"})
    api.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": "http://127.0.0.1:9"})
    mem._fetch_embedding_cached.cache_clear(); mem._embed_backoff_until = 0.0
    t0 = time.monotonic()
    assert mem.embed_text("first") is None
    assert mem.embed_text("second") is None  # skipped by the circuit breaker
    assert time.monotonic() - t0 < 6


def test_cloud_health_without_a_key_makes_no_network_call(api):
    api.put("/api/v1/llm/config", json={"provider": "gemini"})
    health = asyncio.run(PydanticAIProvider().health_check())
    assert health.available is False and "API key" in (health.error or "")


def test_structured_output_prompted_for_claude_native_schema_for_openai(api, vendor):
    from app.agent.providers.pydantic_ai_models import CAPABILITY_OUTPUT_MODELS

    capability = next(iter(CAPABILITY_OUTPUT_MODELS))
    api.put("/api/v1/llm/config", json={"provider": "anthropic", "base_url": vendor.base, "api_key": SECRET, "model": "c"})
    try:
        asyncio.run(PydanticAIProvider().complete_json(capability=capability, system_prompt="s", user_payload={}, json_schema={}))
    except Exception:
        pass  # the canned reply is not valid for this capability; we only care what was sent
    sent = vendor.of("/v1/chat/completions")[-1]["body"]
    assert "response_format" not in sent  # schema travels in the prompt for Claude
    assert any("json" in str(m.get("content", "")).lower() for m in sent["messages"])

    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "g"})
    try:
        asyncio.run(PydanticAIProvider().complete_json(capability=capability, system_prompt="s", user_payload={}, json_schema={}))
    except Exception:
        pass  # the canned reply is not valid for this capability; we only care what was sent
    rf = vendor.of("/v1/chat/completions")[-1]["body"].get("response_format")
    assert rf and rf["type"] == "json_schema"


# --------------------------------------------------------------------------- OpenRouter
def test_openrouter_is_a_keyed_cloud_vendor_without_embeddings(api):
    spec = registry.SPECS["openrouter"]
    assert spec.kind == "cloud" and spec.needs_key and not spec.embeddings and spec.base_url == "https://openrouter.ai/api/v1"
    assert "/" in spec.default_model  # OpenRouter model ids are vendor/model
    assert api.put("/api/v1/llm/config", json={"embedding_provider": "openrouter"}).status_code == 400
    out = api.put("/api/v1/llm/config", json={"provider": "openrouter", "api_key": "sk-or-v1-12345678"}).json()
    assert out["provider"] == "openrouter" and out["providers"]["openrouter"]["has_key"] is True


def test_openrouter_chat_works_and_lists_models_with_their_image_support(api, vendor):
    vendor.models_payload = {"data": [
        {"id": "openai/gpt-4o-mini", "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "meta-llama/llama-3.3-70b-instruct", "architecture": {"input_modalities": ["text"]}},
        {"id": "openai/text-embedding-3-small"},
    ]}
    api.put("/api/v1/llm/config", json={"provider": "openrouter", "base_url": vendor.base, "api_key": SECRET, "model": "openai/gpt-4o-mini"})
    seen = api.post("/api/v1/screen/models", json={"provider": "openrouter"}).json()
    assert seen["ok"] and seen["models"] == [
        {"id": "openai/gpt-4o-mini", "vision": True},
        {"id": "meta-llama/llama-3.3-70b-instruct", "vision": False},
    ]
    first = vendor.of("/v1/models")[0]
    assert first["headers"]["authorization"] == f"Bearer {SECRET}" and first["headers"].get("x-title") == "Pacteus"


# --------------------------------------------------------------------------- Groq
def test_groq_is_a_keyed_cloud_vendor_without_embeddings(api):
    spec = registry.SPECS["groq"]
    assert spec.kind == "cloud" and spec.needs_key and not spec.embeddings and spec.base_url == "https://api.groq.com/openai/v1"
    assert api.put("/api/v1/llm/config", json={"embedding_provider": "groq"}).status_code == 400
    out = api.put("/api/v1/llm/config", json={"provider": "groq", "api_key": "gsk_12345678"}).json()
    assert out["provider"] == "groq" and out["providers"]["groq"]["has_key"] is True and "gsk_12345678" not in str(out)


def test_groq_lists_only_chat_models_and_marks_the_ones_that_see(api, vendor):
    vendor.models_payload = {"data": [
        {"id": "llama-3.3-70b-versatile"},
        {"id": "meta-llama/llama-4-scout-17b-16e-instruct"},
        {"id": "whisper-large-v3-turbo"},
        {"id": "playai-tts"},
        {"id": "meta-llama/llama-guard-4-12b"},
    ]}
    api.put("/api/v1/llm/config", json={"provider": "groq", "base_url": vendor.base, "api_key": SECRET, "model": "llama-3.3-70b-versatile"})
    seen = api.post("/api/v1/screen/models", json={"provider": "groq"}).json()
    assert seen["ok"] and seen["models"] == [
        {"id": "meta-llama/llama-4-scout-17b-16e-instruct", "vision": True},  # models that see are listed first
        {"id": "llama-3.3-70b-versatile", "vision": False},
    ]
    assert vendor.of("/v1/models")[0]["headers"]["authorization"] == f"Bearer {SECRET}"


# --------------------------------------------------------------------------- diagnostics scripts
def test_diagnostic_scripts_run_and_report(api, tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "doctor.sh").write_text('#!/usr/bin/env bash\necho "Pacteus doctor"\nprintf "\\033[31m[FAIL]\\033[0m thing\\n"\nexit 1\n')
    (tools / "diagnose.sh").write_text('#!/usr/bin/env bash\necho "Wrote report"\necho "== services" > "$(dirname "$0")/../diagnose-report.txt"\n')
    monkeypatch.setenv("PACTEUS_REPO_ROOT", str(tmp_path))
    listed = api.get("/api/v1/diagnostics/scripts").json()
    assert [s["id"] for s in listed] == ["doctor", "diagnose"] and all(s["available"] for s in listed)
    doc = api.post("/api/v1/diagnostics/scripts/doctor").json()
    assert doc["exit_code"] == 1 and doc["ok"] is False and "[FAIL] thing" in doc["output"] and "\x1b" not in doc["output"]
    diag = api.post("/api/v1/diagnostics/scripts/diagnose").json()
    assert diag["ok"] is True and "== services" in diag["output"]
    assert api.post("/api/v1/diagnostics/scripts/rm").status_code == 404  # only the two fixed scripts exist


def test_missing_scripts_say_why(api, tmp_path, monkeypatch):
    monkeypatch.setenv("PACTEUS_REPO_ROOT", str(tmp_path))
    assert api.get("/api/v1/diagnostics/scripts").json()[0]["available"] is False
    r = api.post("/api/v1/diagnostics/scripts/doctor")
    assert r.status_code == 404 and "doctor.sh" in r.json()["detail"]
