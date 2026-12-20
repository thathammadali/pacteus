"""Shared HTTP plumbing for model vendors: pooled clients, model listing, embeddings.

One long-lived keep-alive connection pool per (endpoint, key, event loop) replaces the previous
client-per-request pattern, which paid a TCP+TLS handshake and a fresh connection pool on every LLM call.
"""
from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from typing import Any

try:  # Pydantic AI >= 2 wants httpx2 clients; older releases only know httpx. Same API either way.
    import httpx2 as httpx
except ImportError:  # pragma: no cover
    import httpx

from app.agent.providers.registry import SPECS, LLMRuntime, ProviderSpec
from app.config import settings

_LIMITS = httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60.0)
_MAX_CLIENTS = 6

_async_clients: "OrderedDict[tuple, httpx.AsyncClient]" = OrderedDict()
_async_lock = threading.Lock()
_sync_client: httpx.Client | None = None
_sync_lock = threading.Lock()


def shared_async_client(rt: LLMRuntime, timeout: float) -> httpx.AsyncClient:
    """Pooled async client for the current endpoint. Bound to the running event loop (httpx requirement)."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (rt.fingerprint, loop_id)
    with _async_lock:
        client = _async_clients.get(key)
        if client is not None and not client.is_closed:
            _async_clients.move_to_end(key)
            return client
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0), limits=_LIMITS)
        _async_clients[key] = client
        while len(_async_clients) > _MAX_CLIENTS:
            _async_clients.popitem(last=False)  # drop the least recently used; the GC closes its sockets
        return client


def sync_client() -> httpx.Client:
    global _sync_client
    with _sync_lock:
        if _sync_client is None or _sync_client.is_closed:
            _sync_client = httpx.Client(timeout=httpx.Timeout(10.0, connect=4.0), limits=_LIMITS)
        return _sync_client


def auth_headers(spec: ProviderSpec, key: str, *, for_models: bool = False) -> dict[str, str]:
    if spec.id == "anthropic" and for_models:
        # Anthropic's native /v1/models uses x-api-key rather than a bearer token.
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if spec.id == "openrouter":
        headers["X-Title"] = "Pacteus"  # shows the app name on the user's OpenRouter activity page
    return headers


def _models_url(spec: ProviderSpec, base_url: str) -> str:
    return f"{base_url.rstrip('/')}/models"


def _split_models(ids: list[str]) -> dict[str, list[str]]:
    chat: list[str] = []
    emb: list[str] = []
    for raw in ids:
        mid = raw[7:] if raw.startswith("models/") else raw  # Gemini lists "models/<id>"
        low = mid.lower()
        if "embed" in low:
            emb.append(mid)
        elif any(tok in low for tok in ("whisper", "tts", "dall-e", "moderation", "transcribe", "image", "audio", "realtime", "guard", "orpheus")):
            continue
        else:
            chat.append(mid)
    return {"chat": sorted(set(chat)), "embedding": sorted(set(emb))}


async def list_models(provider: str, base_url: str, key: str, *, timeout: float = 6.0) -> dict[str, list[str]]:
    """Ask the vendor which models this key can use. Free (no tokens). Raises httpx errors on failure."""
    spec = SPECS[provider]
    url = _models_url(spec, base_url)
    ids: list[str] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=4.0)) as client:
        params: dict[str, Any] = {"limit": 1000} if spec.models_style == "anthropic" else {}
        resp = await client.get(url, headers=auth_headers(spec, key, for_models=True), params=params)
        resp.raise_for_status()
        data = resp.json()
    seeing: list[str] = []
    for item in data.get("data", data.get("models", [])) or []:
        mid = item.get("id") or item.get("name")
        if mid:
            ids.append(str(mid))
            # OpenRouter says per model what it accepts, which beats guessing from the name.
            if "image" in ((item.get("architecture") or {}).get("input_modalities") or []):
                seeing.append(str(mid))
    out = _split_models(ids)
    if seeing:
        out["vision"] = sorted(set(seeing))
    return out


# ----------------------------------------------------------------------- embeddings
def embedding_request(rt: LLMRuntime, text: str | list[str], model: str | None = None) -> tuple[str, dict[str, str], dict[str, Any]]:
    spec = rt.embedding_spec
    if spec is None:
        raise RuntimeError("Embeddings are turned off in Settings")
    body: dict[str, Any] = {"model": model or rt.embedding_model, "input": text}
    if spec.embedding_dimensions_param:
        body["dimensions"] = settings.embedding_dim  # ask for the 768-d size the pgvector column requires
    headers = {"Content-Type": "application/json", **auth_headers(spec, rt.embedding_api_key)}
    return f"{rt.embedding_base_url.rstrip('/')}/embeddings", headers, body


def check_dim(vec: list[float], model: str) -> list[float]:
    if len(vec) != settings.embedding_dim:
        raise ValueError(
            f"Embedding model {model} returned {len(vec)} dimensions; memory search needs {settings.embedding_dim}. "
            "Pick a 768-dimension embedding model in Settings."
        )
    return vec
