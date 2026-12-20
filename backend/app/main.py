"""Pacteus FastAPI modular monolith entrypoint."""
from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import (
    auth as auth_routes,
    chat,
    companion,
    downloads as downloads_routes,
    health,
    identity_constitution,
    diag_scripts,
    integrations_diagnostics,
    life_history,
    llm_settings,
    voice,
    planning,
    realtime_ingest,
    relationships_planning,
    runtime_export,
    mcp as mcp_routes,
    agent as agent_routes,
    screen,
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
from app.security import TokenAuthMiddleware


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

            with db.begin_nested():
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
        from app.mcp.manager import manager as mcp_manager

        await mcp_manager.close_all()  # MCP servers are child processes: do not leave them behind


def _mount_web(app: FastAPI) -> None:
    """Serve the exported web app (single-page) from `PACTEUS_WEB_DIR` so one server hosts API + UI."""
    if not settings.web_dir:
        return
    root = Path(settings.web_dir).resolve()
    index = root / "index.html"
    if not index.is_file():
        return

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (root / full_path).resolve()
        if full_path and root in candidate.parents:
            if candidate.is_dir() and (candidate / "index.html").is_file():
                # Static pages such as /download -> download/index.html
                return FileResponse(candidate / "index.html")
            if candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index)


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
    if settings.api_token:
        # Bearer-token auth is header based (no cookies), so any origin may call the API; the token is the gate.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    else:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_origin_regex=r"^(https?|tauri)://(localhost|127\.0\.0\.1|tauri\.localhost)(:\d+)?$",
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(TokenAuthMiddleware)
    app.include_router(health.router)
    app.include_router(auth_routes.router)
    app.include_router(downloads_routes.router)
    app.include_router(chat.router)
    app.include_router(companion.router)
    app.include_router(identity_constitution.router)
    app.include_router(planning.router)
    app.include_router(relationships_planning.router)
    app.include_router(life_history.router)
    app.include_router(integrations_diagnostics.router)
    app.include_router(diag_scripts.router)
    app.include_router(runtime_export.router)
    app.include_router(realtime_ingest.router)
    app.include_router(llm_settings.router)
    app.include_router(voice.router)
    app.include_router(voice.tts_router)
    app.include_router(screen.router)
    app.include_router(mcp_routes.router)
    app.include_router(agent_routes.router)
    _mount_web(app)
    return app


app = create_app()
