"""Model-vendor settings: choose LM Studio / Ollama / OpenAI / Claude / Gemini / Mistral / OpenRouter / Groq, set model, endpoint, key.

API keys are write-only: they are accepted here and never returned by any endpoint."""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.providers import config_service, local_embedder, registry, transport
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider, _short_error
from app.infrastructure.db import get_db

router = APIRouter(prefix="/api/v1/llm", tags=["llm"])


class LLMConfigIn(BaseModel):
    provider: str | None = Field(default=None, description="lmstudio | ollama | openai | anthropic | gemini | mistral | openrouter | groq")
    model: str | None = None
    base_url: str | None = Field(default=None, description="Override the vendor endpoint ('' = vendor default)")
    api_key: str | None = Field(default=None, description="Write-only. '' clears the saved key.")
    embedding_provider: str | None = Field(default=None, description="auto | off | lmstudio | ollama | openai | gemini")
    embedding_model: str | None = None
    embedding_keep_loaded_s: int | None = Field(default=None, description="Built-in embedder: seconds to keep the model in RAM (0 = unload at once)")


class LLMTestIn(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = Field(default=None, description="Test this key without saving it; omitted = use the saved one")
    model: str | None = None
    deep: bool = Field(default=False, description="Also send one tiny completion (uses a few tokens)")


@router.get("/providers")
def get_providers() -> list[dict[str, Any]]:
    return config_service.catalog()


@router.get("/config")
def get_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return config_service.public_view(db)


@router.put("/config")
def put_config(body: LLMConfigIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return config_service.update(db, body.model_dump(exclude_unset=True), actor="user")
    except config_service.LLMConfigError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/test")
async def test_connection(body: LLMTestIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Validate a vendor/key/endpoint and list its models. Nothing is saved."""
    stored = config_service.load_stored(db)
    provider = body.provider or stored.get("provider") or registry.settings.llm_backend or registry.DEFAULT_PROVIDER
    if provider not in registry.SPECS:
        raise HTTPException(status_code=400, detail=f"Unknown provider '{provider}'")
    spec = registry.SPECS[provider]
    try:
        base_url = config_service._clean_url(body.base_url) if body.base_url else registry.resolved_base_url(provider, stored)
    except config_service.LLMConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    base_url = base_url or registry.resolved_base_url(provider, stored)
    key = (body.api_key or "").strip() or registry.resolve_key(provider, stored)[0]
    model = (body.model or "").strip() or registry.resolved_model(provider, stored)

    if spec.needs_key and not key:
        return {"ok": False, "provider": provider, "error": f"No API key set for {spec.label}.", "models": [], "embedding_models": []}
    t0 = time.perf_counter()
    try:
        listed = await transport.list_models(provider, base_url, key, timeout=8.0)
    except Exception as exc:
        resp = getattr(exc, "response", None)
        if resp is not None and getattr(resp, "status_code", None) in (401, 403):
            return {"ok": False, "provider": provider, "error": "The API key was rejected.", "models": [], "embedding_models": []}
        if resp is not None:
            return {"ok": False, "provider": provider, "error": _short_error(exc), "models": [], "embedding_models": []}
        return {"ok": False, "provider": provider, "error": f"Could not reach {base_url}: {_short_error(exc)}", "models": [], "embedding_models": []}

    result: dict[str, Any] = {
        "ok": True,
        "provider": provider,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0),
        "models": listed["chat"],
        "embedding_models": listed["embedding"],
        "model_found": (model in listed["chat"]) if listed["chat"] else None,
    }
    if body.deep:
        rt = registry.replace_for_probe(registry.build_runtime(stored), provider, base_url, key, model)
        probe = PydanticAIProvider()
        probe.runtime, probe.base_url, probe.api_key, probe.model_name = rt, rt.base_url, rt.api_key, rt.model
        try:
            out = await probe.complete_text(system_prompt="Reply with the single word: ok", user_prompt="ping", timeout=30.0)
            result["completion_ok"] = True
            result["completion_ms"] = round(out.latency_ms)
            result["tokens"] = (out.prompt_tokens or 0) + (out.completion_tokens or 0)
        except Exception as exc:
            result["ok"] = False
            result["completion_ok"] = False
            result["error"] = f"Model call failed: {_short_error(exc)}"
    return result


# ----------------------------------------------------------------------------------------------- built-in embeddings
def _builtin_model(db: Session) -> str:
    return config_service.public_view(db)["builtin_embedding"]["model"]


@router.get("/embeddings/status")
def builtin_embedding_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    return local_embedder.LOCAL.status(_builtin_model(db))


@router.post("/embeddings/prepare")
def builtin_embedding_prepare(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Download the selected built-in embedding model in the background."""
    try:
        return local_embedder.LOCAL.prepare(_builtin_model(db))
    except local_embedder.EmbedderError as exc:
        raise HTTPException(status_code=501, detail=str(exc))


@router.post("/embeddings/unload")
def builtin_embedding_unload() -> dict[str, Any]:
    local_embedder.LOCAL.unload()
    return {"ok": True}
