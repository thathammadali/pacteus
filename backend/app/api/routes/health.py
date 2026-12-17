"""Health & diagnostics endpoint."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.agent.providers.base import ProviderHealth
from app.agent.providers.factory import get_default_provider
from app.api.schemas import HealthOut
from app.infrastructure.cache import cache_backend
from app.infrastructure.db import check_postgres_health, get_db, get_recent_db_errors
from app.memory.service import get_last_embedding_error

router = APIRouter(prefix="/api/v1", tags=["health"])

_HEALTH_PROBE_TTL_SECONDS = 10.0
_last_probe_ts: float = 0.0
_last_probe_key: tuple[str, str] | None = None
_last_probe_result: ProviderHealth | None = None


async def _get_cached_llm_health() -> ProviderHealth:
    global _last_probe_ts, _last_probe_key, _last_probe_result
    provider = get_default_provider()
    key = (
        str(getattr(provider, "base_url", "")),
        str(getattr(provider, "model", "")),
    )
    now = time.monotonic()
    if (
        _last_probe_result is not None
        and _last_probe_key == key
        and (now - _last_probe_ts) < _HEALTH_PROBE_TTL_SECONDS
    ):
        return _last_probe_result

    try:
        llm_health = await asyncio.wait_for(provider.health_check(), timeout=2.0)
    except asyncio.TimeoutError:
        if _last_probe_result is not None and _last_probe_key == key:
            return _last_probe_result
        llm_health = ProviderHealth(
            available=False,
            provider="openai_compatible",
            model=key[1],
            error="LLM health probe timed out after 2.0s",
        )
    except Exception as exc:
        llm_health = ProviderHealth(
            available=False,
            provider="openai_compatible",
            model=key[1],
            error=str(exc),
        )

    _last_probe_ts = now
    _last_probe_key = key
    _last_probe_result = llm_health
    return llm_health


@router.get("/health", response_model=HealthOut)
async def get_health(db: Session = Depends(get_db)) -> HealthOut:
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
        llm_available_models=llm_health.available_models,
        llm_error=llm_health.error,
        embedding_error=get_last_embedding_error(),
    )
