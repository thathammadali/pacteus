# Pacteus

Local-first AI personal companion and life-management modular monolith built against [DOCS/Personal_OS_PRD.md](DOCS/Personal_OS_PRD.md) (v1.2) and [DOCS/Personal_OS_TRD.md](DOCS/Personal_OS_TRD.md) (v0.2).

## Architecture & Stack (Aligned with TRD §3)

- **Backend (`backend/app/`)**: Python + FastAPI + Pydantic v2 + SQLAlchemy 2.0 + Alembic.
- **Agent Runtime**: **Pydantic AI** (`pydantic-ai-slim[openai]`, default `PydanticAIProvider` with typed Pydantic v2 output models) behind a replaceable `ModelProvider` protocol (`OpenAICompatibleProvider` fallback available via `PACTEUS_LLM_PROVIDER=openai_compat`).
- **Database & Vector Search**: PostgreSQL + `pgvector` (`PortableVector(768)` compiling to `VECTOR(768)` on PostgreSQL).
- **Workflow Orchestration & Scheduling**: **Temporal** (`temporalio` SDK: 6 `@workflow.defn` durable workflows, 7 idempotent `@activity.defn` activities, Temporal Schedules with bounded catch-up windows, standalone `temporal_worker.py`), with transparent SQLAlchemy durable fallback when no Temporal server is running.
- **Cache & Coordination**: **Redis** (`RedisCacheBackend` with atomic lease locks `SET NX EX` + `pacteus:events` Pub/Sub SSE fan-out + safe in-memory fallback on outage/restart).
- **Local LLM & Embeddings**: LM Studio OpenAI-compatible runtime (`qwen3.5-4b` + `/v1/embeddings` for `text-embedding-nomic-embed-text-v1.5`) + 11 dev-time **DSPy** validation-selected frozen `.v1.json` artifacts (zero runtime DSPy dependency).
- **Desktop Companion (`apps/desktop/`)**: **Tauri 2** (Rust `src-tauri/` + `pacteus_core` crate + tray icon + Wayland/X11/Windows capability matrix + persisted window state + Tauri 2 ACL capabilities).
- **Web Dashboard (`apps/web/`)**: **Next.js 16.5** (Turbopack) + React 19 + TypeScript + Tailwind CSS structured strictly around **ME**, **PRESENT**, **PAST**, and **FUTURE**.
- **Activity Collection**: **ActivityWatch** (`:5600`) and **Screenpipe** (`:3030`, explicit `observe_screen_context` permission gate + secret redaction) adapters + safe trusted-registry OS `AppController`.

## Idempotent Installer (Includes ActivityWatch & Screenpipe)

### Linux
```bash
./infrastructure/install.sh --dry-run   # preview changes
./infrastructure/install.sh             # idempotently installs backend, web, desktop deps, ActivityWatch, Screenpipe & systemd/autostart units
```
Pass `--install-rust --with-system-deps` if you also want the installer to install Rust (`rustup`) and Tauri 2 Linux dev headers (`libwebkit2gtk-4.1-dev`, `librsvg2-dev`, `libsoup-3.0-dev`, `libayatana-appindicator3-dev`).

### Windows
```powershell
.\infrastructure\install.ps1 -DryRun
.\infrastructure\install.ps1
```

## Development & Tests

```bash
# Backend + Temporal + Pydantic AI + pgvector + Installer idempotency tests
cd backend && ./.venv/bin/pytest -v

# Start backend & Temporal worker
cd backend && ./.venv/bin/uvicorn app.main:app --reload --port 8000
cd backend && ./.venv/bin/python -m app.jobs.temporal_worker

# Web dashboard (Next.js 16.5)
cd apps/web && npm run dev

# Tauri 2 Desktop Companion
cd apps/desktop && npm run tauri dev
```
