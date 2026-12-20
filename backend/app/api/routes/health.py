"""Health & diagnostics endpoint."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.agent.providers.base import ProviderHealth
from app.agent.providers.factory import get_default_provider
from app.api.schemas import HealthOut
from app.config import settings
from app.infrastructure.cache import cache_backend
from app.infrastructure.db import check_postgres_health, get_db, get_recent_db_errors
from app.memory.service import get_last_embedding_error
from app.security.auth import extract_token, token_matches

router = APIRouter(prefix="/api/v1", tags=["health"])

_HEALTH_PROBE_TTL_SECONDS = 10.0
# Hosted vendors are probed far less often: each probe is a billable-quota API call over the internet.
_HEALTH_PROBE_TTL_CLOUD_SECONDS = 300.0
_last_probe_ts: float = 0.0
_last_probe_key: tuple | None = None
_last_probe_result: ProviderHealth | None = None


async def _get_cached_llm_health() -> ProviderHealth:
    global _last_probe_ts, _last_probe_key, _last_probe_result
    provider = get_default_provider()
    rt = getattr(provider, "runtime", None)
    key = rt.fingerprint if rt is not None else (str(getattr(provider, "base_url", "")), str(getattr(provider, "model", "")))
    ttl = _HEALTH_PROBE_TTL_CLOUD_SECONDS if (rt is not None and rt.spec.kind == "cloud") else _HEALTH_PROBE_TTL_SECONDS
    now = time.monotonic()
    if (
        _last_probe_result is not None
        and _last_probe_key == key
        and (now - _last_probe_ts) < ttl
    ):
        return _last_probe_result

    try:
        llm_health = await asyncio.wait_for(provider.health_check(), timeout=2.0 if (rt is None or rt.spec.kind == "local") else 7.0)
    except asyncio.TimeoutError:
        if _last_probe_result is not None and _last_probe_key == key:
            return _last_probe_result
        llm_health = ProviderHealth(
            available=False,
            provider="openai_compatible",
            model=str(getattr(provider, "model", "")),
            error="LLM health probe timed out after 2.0s",
        )
    except Exception as exc:
        llm_health = ProviderHealth(
            available=False,
            provider="openai_compatible",
            model=str(getattr(provider, "model", "")),
            error=str(exc),
        )

    _last_probe_ts = now
    _last_probe_key = key
    _last_probe_result = llm_health
    return llm_health


@router.get("/health", response_model=HealthOut)
async def get_health(request: Request, db: Session = Depends(get_db)) -> HealthOut:
    auth_required = bool(settings.api_token)
    authenticated = token_matches(extract_token(request.scope), settings.api_token)
    if auth_required and not authenticated:
        # The probe is public so clients can discover that a token is needed; reveal nothing else.
        return HealthOut(
            status="ok",
            database="ok",
            cache_mode="hidden",
            llm_available=False,
            llm_model="",
            auth_required=True,
            authenticated=False,
        )
    ok, db_err = check_postgres_health(db)
    llm_health = await _get_cached_llm_health()

    return HealthOut(
        status="ok" if ok else "error",
        database="ok" if ok else "Database not working",
        database_error=db_err,
        database_logs=[] if ok else get_recent_db_errors(),
        cache_mode=cache_backend.mode,
        llm_available=llm_health.available,
        llm_model=llm_health.model,
        llm_provider=llm_health.provider,
        llm_available_models=llm_health.available_models,
        llm_error=llm_health.error,
        embedding_error=get_last_embedding_error(),
        auth_required=auth_required,
        authenticated=True,
    )
