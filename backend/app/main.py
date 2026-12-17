"""Pacteus FastAPI modular monolith entrypoint."""
from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import (
    chat,
    companion,
    health,
    identity_constitution,
    integrations_diagnostics,
    life_history,
    planning,
    relationships_planning,
    runtime_export,
)
from app.chat import service as chat_svc
from app.companion import state_manager as comp_mgr
from app.config import settings
from app.cores import service as cores_svc
from app.identity import service as identity_svc
from app.infrastructure.db import (
    Base,
    SessionLocal,
    engine,
    ensure_postgres_extensions,
    ensure_postgres_schema_upgrades,
    get_recent_db_errors,
    record_db_error,
)
from app.infrastructure.telemetry import get_or_create_settings
from app.integrations.collector_manager import collector_manager
from app.jobs import scheduler as job_scheduler
from app.jobs import workflow_runtime as wf_rt
from app.onboarding import service as onboarding_svc


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    try:
        ensure_postgres_extensions(engine)
        Base.metadata.create_all(bind=engine)
        ensure_postgres_schema_upgrades(engine)
    except Exception as exc:
        record_db_error("startup", exc)
        raise
    with SessionLocal() as db:
        identity_svc.get_or_create_profile(db)
        cores_svc.seed_cores(db)
        cores_svc.backfill_core_scores(db)
        try:
            from app.memory import knowledge_index

            knowledge_index.sync_all_knowledge_embeddings(db, only_missing=True)
        except Exception as exc:
            record_db_error("knowledge_index_sync", exc)
        get_or_create_settings(db)
        job_scheduler.seed_default_jobs(db)
        wf_rt.recover_pending_workflows(db)
        comp_mgr.get_or_restore_companion_state(db)
        chat_svc.ensure_daily_greeting_if_due(db)
        comp_mgr.get_or_restore_companion_state(db)
        onboarding_svc.ensure_onboarding_conversation(db)
        db.commit()

    if settings.enable_background_loops:
        collector_manager.start(interval_seconds=settings.collector_poll_interval_seconds)

    try:
        yield
    finally:
        if settings.enable_background_loops:
            await collector_manager.stop()


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    @app.exception_handler(SQLAlchemyError)
    async def _sqlalchemy_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        record_db_error(f"{request.method} {request.url.path}", exc)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Database not working",
                "error": f"{type(exc).__name__}: {exc}",
                "logs": get_recent_db_errors(),
            },
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=r"^(https?|tauri)://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(companion.router)
    app.include_router(identity_constitution.router)
    app.include_router(planning.router)
    app.include_router(relationships_planning.router)
    app.include_router(life_history.router)
    app.include_router(integrations_diagnostics.router)
    app.include_router(runtime_export.router)
    return app


app = create_app()
