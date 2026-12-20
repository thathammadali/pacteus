# Pacteus

Local-first AI personal companion and life-management system (your "Personal OS"). Product docs:
[PRD](DOCS/Personal_OS_PRD.md) · [TRD](DOCS/Personal_OS_TRD.md). Engineering docs: [docs/](docs/README.md).

```
 [Mobile]  Expo / React Native ──┐
                                 ├──►  [Server]  FastAPI · Postgres+pgvector · Redis · Temporal · web UI
 [Desktop] Tauri v2 (+ agent) ───┘            ▲  REST /api/v1/*  ·  WS /events/ws  ·  WS /ingest/ws
```

One server holds the data and logic. Mobile, web and desktop are thin clients that share a single React Native UI.
The desktop app additionally streams local ActivityWatch / Screenpipe activity to the server.

## Repository layout

```
backend/                 Server: FastAPI app (app/), Alembic migrations, tests
  app/api/               HTTP + WebSocket routes        app/security/   API-token auth
  app/ingest/            Collector ingest (REST + WS)   app/integrations/ ActivityWatch / Screenpipe adapters
  app/{chat,tasks,reminders,planning,memory,semantic,...}   Domain modules
apps/
  web/                   Expo web shell; `public/download/` = download page; build → apps/web/dist
  mobile/                Expo native shell (Android / iOS)
  desktop/               Tauri v2: src-tauri/ (Rust, collector_agent.rs, server_config.rs), frontend/ (floating companion)
packages/
  app/                   Shared React Native UI: views/, screens/, ui/ primitives, lib/
  api/                   Typed API client + connection model
infrastructure/          install.sh / install.ps1 / uninstall.sh, docker-compose.yml, systemd + autostart units
tools/                   set-version.mjs (release versioning), codemod.mjs (historic web→RN port), cleanup-legacy.sh
.github/workflows/       ci.yml (tests on every push/PR), release.yml (installers → GitHub Releases)
docs/                    Engineering docs (start at docs/README.md)         DOCS/   PRD + TRD
Dockerfile               Server image (backend + web build)
```

## Quick start

```bash
npm install                                         # once, at the repo root
npm run web:build                                   # exports the UI to apps/web/dist
export PACTEUS_API_TOKEN=devtoken PACTEUS_WEB_DIR=$PWD/apps/web/dist
cd backend && ./.venv/bin/uvicorn app.main:app --port 18420     # → http://localhost:18420
```

Full setup, commands and configuration: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md). Running it for real:
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). Shipping installers: [docs/RELEASING.md](docs/RELEASING.md).

| I want to… | Run |
|---|---|
| Install on this Linux machine (services + desktop app) | `infrastructure/install.sh` |
| Run the server in Docker | `docker compose -f infrastructure/docker-compose.yml up -d --build` |
| Hot-reload the UI | `npm run web:dev` |
| Run the mobile app | `npm run mobile:start` |
| Run the desktop app in dev | `npm run desktop:dev` |
| Test everything | `npm run typecheck && (cd backend && ./.venv/bin/pytest -q) && npm run test:rust -w @pacteus/desktop` |
| Ship a release | `node tools/set-version.mjs 0.3.0`, commit, `git tag v0.3.0 && git push --tags` |

## Stack

- **Server**: Python, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, **Pydantic AI** (behind a replaceable `ModelProvider`), **Temporal** durable workflows with a
  SQLAlchemy fallback, **Redis** (leases + event fan-out, in-memory fallback), PostgreSQL + `pgvector` (768-dim), LM Studio-compatible LLM + embeddings.
- **UI**: React Native 0.88 + React 19 + NativeWind, via **Expo** (web through react-native-web), organised around ME, PRESENT, PAST and FUTURE.
- **Desktop**: **Tauri v2** (Rust, `pacteus_core` crate, tray, Wayland/X11/Windows capability matrix, window state, ACL capabilities) + local collector agent.
- **Collectors**: ActivityWatch (`:5600`) and Screenpipe (`:3030`, behind the explicit `observe_screen_context` permission, secret redaction); safe trusted-registry `AppController`.
