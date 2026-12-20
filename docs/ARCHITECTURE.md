# Architecture

Pacteus is one **server** and two kinds of **client**. All product logic lives on the server; clients are thin.

```
 [Mobile]  Expo / React Native ──┐
                                 │  HTTPS REST   /api/v1/*             Authorization: Bearer <token>
                                 ├─ WebSocket    /api/v1/events/ws     realtime events (server → client)
 [Web]     Expo web (same UI) ───┤
                                 │                                     ┌───────────────────────────────┐
 [Desktop] Tauri v2 ─────────────┘  WebSocket    /api/v1/ingest/ws ───►│ [Server]                      │
   • shared UI (same code)          REST         /api/v1/ingest/raw    │  FastAPI · Postgres+pgvector  │
   • floating companion             REST         /api/v1/ingest/cursor │  Redis · Temporal · LLM       │
   • collector agent                                                   │  serves the web build at "/"  │
                                                                       └───────────────────────────────┘
```

## Components

| Component | Path | Stack | Role |
|---|---|---|---|
| Server | `backend/` | Python, FastAPI, SQLAlchemy 2, Alembic, Pydantic AI, Temporal, Redis, Postgres + pgvector | Database, business logic, LLM agent, realtime events, serves the web build |
| Shared UI | `packages/app/` | React Native 0.88, React 19, NativeWind (Tailwind) | All 17 views, written once; runs on web, iOS, Android and inside Tauri |
| API client | `packages/api/` | TypeScript | Typed REST/WebSocket client + connection model (server URL + token) |
| Web | `apps/web/` | Expo + react-native-web | Static export (`apps/web/dist`) served by the server at `/`; also the page `/download` |
| Mobile | `apps/mobile/` | Expo (React Native) | Android / iOS shell around the shared UI |
| Desktop | `apps/desktop/` | Tauri v2, Rust (`pacteus_core` crate) | Window shell (loads the same web build), tray, floating companion, **collector agent** |

Rule of thumb: UI changes go in `packages/app`; protocol changes touch `packages/api` and `backend/app/api`; anything that must read the
local machine (ActivityWatch, Screenpipe, tray, shortcuts) belongs in `apps/desktop/src-tauri`.

## Authentication

A single shared API token.

- Server: `PACTEUS_API_TOKEN`. Unset = open API (local single-machine development only).
- Clients send `Authorization: Bearer <token>`. Browsers cannot set headers on WebSockets/EventSource, so those two accept `?token=`.
- `GET /api/v1/health` is public and reports `auth_required` / `authenticated`, which the connect screen uses to tell
  "wrong token" from "server unreachable".
- Failed HTTP auth → `401`; failed WebSocket auth → close code `4401`.
- Mobile/web keep the token in secure storage / local storage; the desktop app keeps it in `~/.config/pacteus/server.json` (mode 600).
- Token comparison is constant-time. It is a bearer secret: use **HTTPS** whenever the server is not on a trusted network.

## Realtime

`WS /api/v1/events/ws` pushes `{ "event_type": ..., "data": ... }` frames (reminder fired, task changed, intervention created …).
The old SSE endpoint `/api/v1/events/stream` is kept for compatibility. Redis pub/sub fans events out across workers; without Redis an
in-memory fallback is used.

## Collectors: hybrid sync (push backfill, then stream)

The server does **not** reach into the user's machine. A desktop agent reads ActivityWatch (`:5600`) and Screenpipe (`:3030`) locally and pushes:

1. `GET /api/v1/ingest/cursor` – what the server already has (per ActivityWatch bucket, Screenpipe timestamp), which apps are denied,
   whether monitoring is paused, and whether Screenpipe is enabled **and** permitted (`observe_screen_context`).
2. **Backfill** everything newer than the cursor via `POST /api/v1/ingest/raw`.
3. **Stream** live batches over `WS /api/v1/ingest/ws` (`batch` → `ack`, `hello`, `ping`/`pong`, `error`; sequence numbers per batch).
4. On a WebSocket failure the agent falls back to REST and reconnects with exponential backoff, re-reading the cursor first.

Server side the raw payloads are replayed through the same Python adapters as before, so behaviour matches the old polling path. Events
older than 20 minutes are stored with their real timestamps but never trigger interventions or LLM calls. Denied apps are dropped on
the client *and* checked on the server. Pushes are idempotent (dedupe), so re-sending is safe.

`PACTEUS_ENABLE_LOCAL_COLLECTORS=true` re-enables direct polling for a server that runs on the same machine as the collectors.
`GET /api/v1/integrations/status` reports `mode: remote_agents` and per-source `ok | stale | no_agent | disabled | paused`.

## Serving the web build

With `PACTEUS_WEB_DIR` set, the server serves that directory at `/` (single-page fallback to `index.html`; `/download` →
`download/index.html`; `/api/*` never falls back). The auth middleware only guards `/api/*`, so the UI and download page load without a token.

## Data and configuration

Environment variables use the `PACTEUS_` prefix (`PERSONAL_OS_` is still accepted). See `backend/app/config.py` for the full list and
[DEVELOPMENT.md](DEVELOPMENT.md#configuration) for the important ones.

Database schema is managed by Alembic (`backend/alembic.ini`); the installer and Dockerfile run migrations.

## LLM providers

All eight vendors (LM Studio, Ollama, OpenAI, Claude, Gemini, Mistral, OpenRouter, Groq) are reached through the OpenAI-compatible client already in
the backend, so no vendor SDK is loaded. `backend/app/agent/providers/` holds the pieces:

- `registry.py`: vendor catalog and one immutable in-memory runtime snapshot (the DB is re-read only after a change, at start, and at most every 30 s so the worker sees changes).
- `config_service.py` and `api/routes/llm_settings.py`: `GET /api/v1/llm/{providers,config}`, `PUT /api/v1/llm/config`, `POST /api/v1/llm/test`.
- `transport.py`: pooled keep-alive HTTP clients, model listing, embeddings.

Rules: API keys live in the `llm_config` table (not `app_settings`), are write-only, and an env key wins. Local vendors use JSON-schema
structured output and the full sampling knobs; hosted vendors get prompted JSON and only portable parameters (`temperature`, `max_tokens`).
Memory embeddings are made by the server itself (`local_embedder.py`, ONNX via `fastembed`, 768-d, CPU), so the chat vendor, including
LM Studio, is only used for chat. The embedding setting is `auto`/`builtin` (default), `off` (keyword search only) or a vendor's own
embedding API. The model is downloaded once, loaded on first use and freed after `keep_loaded_s`. Selecting a vendor in Settings lists its
models (`POST /api/v1/llm/test`); if the vendor is unreachable the model and memory controls stay disabled. Hosted health probes are cached for
5 minutes and never run without a key.

## The agent (chat, voice, screen planning, mentor)

```
message -> app/agent/core/chat.py: store it; context.py builds the standing picture (About you, matching memories, today, cores,
           open follow-ups, MCP servers)
        -> loop.py: model returns {thought, calls[], then}; tools.py runs them (reads; writes through the proposal executor,
           recorded for Undo by undo.py; MCP through mcp_tools.py); repeat until "reply" (max 5 steps)
        -> loop.write_reply: the answer; chat.progress events stream each step
        -> memory_pass.py (background): index the turn, add/correct/forget memories, rewrite About you
mentor  -> collector loop every ~5 min: mentor/signals.py (no model) -> engine.py (choose, escalate, write) -> interventions
screen  -> /api/v1/screen/plan: integration phrases (no model) else screen/agent.py (MCP tools, app actions, checked scripts,
           look; may ask the desktop to report back with `session`/`results`)
```

Settings: `llm_config.config["agent"]`. Old pipeline: `chat_engine = legacy`. Details: [AGENT.md](AGENT.md).

## Voice input and output

Desktop app only records; the server transcribes; the desktop app then posts the text as a normal Daily Chat message.

```
hotkey / tray / mic button / `pacteus --voice-toggle`
   -> desktop (voice.rs): cpal microphone -> 16 kHz mono WAV (energy VAD stops after silence)
   -> POST /api/v1/stt/transcribe  (server: local faster-whisper | OpenAI | Gemini)
   -> POST /api/v1/chat/messages   (same path as typing)
   -> `voice-state` events (listening / transcribing / sending / done / error) to every window
   -> reply text -> POST /api/v1/tts/speak (server: Piper | OpenAI | Gemini, returns a WAV)
   -> desktop (speech.rs): cpal output plays it; `speaking` / `spoken` events; Esc, a new recording or a newer reply stops it
```

Typed replies are spoken only when the server's `tts.mode` is `always`: the floating chat and Chat view call `speak_reply`
(desktop) or `lib/speech.ts` (browser). Server code: `backend/app/voice/tts.py`.

Details and decisions are in [VOICE.md](VOICE.md). Server code: `backend/app/voice/stt.py`, `backend/app/api/routes/voice.py`.
Desktop code: `apps/desktop/src-tauri/src/voice.rs`. Shared UI: `packages/app/src/views/VoiceSettingsPanel.tsx`,
`VoiceStatusPill.tsx`.

## Screen assistant

```
hotkey / tray / `pacteus --assist-toggle` -> desktop (assist.rs): phase Awaiting, floating chat asks "what do you need?"
type it (companion / main-window pill)  or  say it (voice.rs routes the transcript here while Awaiting)
POST /api/v1/screen/plan   server: app integration (YAML, docs/INTEGRATIONS.md) -> phrases, else text model -> actions / "look" steps
for an app with an integration: desktop presses its shortcuts / runs its commands (assist.rs `run_ops_step`), checks the result, and
falls back to the vision loop for a step that failed or that needs eyes. Otherwise the vision loop. There is no step limit; only
failures count ("Retrying (n/max_retries)"). Everything the desktop waits on races an interrupt (stop / steer), so Stop is instant:
   desktop (screen_capture.rs): newest Screenpipe frame (+ accessibility elements with boxes), shrunk to <= 1280 px JPEG
   -> POST /api/v1/screen/step   server: vision model (Settings > Screen assistant) proposes ONE step;
                                 screen/assistant.py decides show vs do, applies the safety guards, returns the step
   <- {action, x, y (0..1 of the screenshot), label, say, text, key, confirm, mode: show|do}
   point  -> overlay.rs: `pacteus --overlay` (GTK on XWayland) glides a cursor, ring and caption; waits for you, looks again
   click/type/key/scroll -> input.rs: portal RemoteDesktop (saved restore token) | xdotool (X11) | ydotool;
                            "Ask each time" waits for OK first; then waits for a newer frame and looks again
```

An integration action may call a tool of an **MCP server** instead of pressing keys: the plan carries an `{"op":"mcp"}` step, the desktop POSTs it to
`/api/v1/mcp/call`, the server applies the per-tool policy (allow / ask -> 409 until the user confirms / deny) and relays the call to the server process
(`backend/app/mcp/manager.py`, one persistent connection per server, stopped when idle). See [MCP.md](MCP.md).

A message sent while a task runs goes to `POST /api/v1/screen/intervene` (`screen/intervention.py`: rules first, text model if unsure)
and comes back as stop / replace / adapt / queue.

The server holds the policy (it is the one place a small model cannot talk its way past); the desktop holds the screen, the cursor and
the input devices, so the server never has to reach Screenpipe or the mouse. Settings live under `llm_config.config["screen_assistant"]`.
Details, limits and setup are in [SCREEN_ASSISTANT.md](SCREEN_ASSISTANT.md). Server code: `backend/app/screen/`,
`backend/app/api/routes/screen.py`. Desktop code: `apps/desktop/src-tauri/src/{assist,screen_capture,overlay,input}.rs`.
Shared UI: `packages/app/src/views/ScreenAssistantPanel.tsx`, `AssistStatusPill.tsx`.
