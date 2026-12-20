# Development

## Prerequisites

| Need | For | Notes |
|---|---|---|
| Node 22 + npm 10 | web, mobile, desktop tooling | one `npm install` at the repo root (npm workspaces) |
| Python 3.12+ | server | venv at `backend/.venv` |
| PostgreSQL 16 + `pgvector`, Redis | server | `docker compose -f infrastructure/docker-compose.yml up -d postgres redis` is the easy way |
| Rust (stable) + Tauri Linux libs | desktop | `libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libsoup-3.0-dev libxdo-dev libssl-dev patchelf` |
| Android SDK + JDK 17 | native Android builds | only for `expo run:android` / APK builds; CI does this for releases |
| An OpenAI-compatible LLM server | chat / agent | LM Studio default: `http://localhost:1234/v1` |

## First run

```bash
npm install                                   # JS workspace

python3 -m venv backend/.venv
backend/.venv/bin/pip install -e "backend[dev]"
(cd backend && .venv/bin/alembic upgrade head)

# server (API + built web UI on :18420)
npm run web:build
export PACTEUS_API_TOKEN=devtoken PACTEUS_WEB_DIR=$PWD/apps/web/dist
(cd backend && .venv/bin/uvicorn app.main:app --reload --port 18420)
```

Open <http://localhost:18420>, enter `http://localhost:18420` and your token.

For UI work use the Expo dev server with hot reload instead (`npm run web:dev`, <http://localhost:18421>), pointed at the same server.

## Everyday commands

| Task | Command |
|---|---|
| Typecheck shared UI + API client | `npm run typecheck` |
| Web dev server | `npm run web:dev` |
| Web static export → `apps/web/dist` | `npm run web:build` |
| Mobile dev server (Expo Go / dev client) | `npm run mobile:start` |
| Check the Android / iOS JS bundles compile | `npm run mobile:bundle:android` / `mobile:bundle:ios` |
| Native Android run | `cd apps/mobile && npx expo run:android` |
| Desktop dev (hot reload) | `npm run desktop:dev` |
| Desktop release build (current OS) | `npm run desktop:build` |
| Desktop Rust tests | `npm run test:rust -w @pacteus/desktop` |
| Backend tests | `cd backend && .venv/bin/pytest -q` |
| Set the release version everywhere | `node tools/set-version.mjs 0.3.0` |
| Check all manifests agree | `node tools/set-version.mjs --check` |

Backend tests need Postgres with a `personal_os_test` database (`personal_os` / `personal_os_dev`). The semantic-memory test needs the built-in embedding model downloaded
(it skips otherwise); a few tests need a Temporal download and are expected to fail offline; `tests/test_deterministic_fixtures.py` needs an external dataset.

### Live end-to-end test of the desktop collector agent

```bash
PACTEUS_TEST_SERVER=http://127.0.0.1:18420 PACTEUS_TEST_TOKEN=devtoken \
  cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --lib -- --ignored --test-threads=1
```

## Configuration

Server (environment, or `~/.config/pacteus/server.env` for the systemd service, or `infrastructure/.env` for Docker):

| Variable | Default | Meaning |
|---|---|---|
| `PACTEUS_API_TOKEN` | unset (open) | Shared bearer token. **Required** for any non-local deployment |
| `PACTEUS_WEB_DIR` | unset | Directory with the web export to serve at `/` |
| `PACTEUS_BIND_HOST` | `127.0.0.1` | systemd service only: set `0.0.0.0` for LAN/phone access |
| `PACTEUS_DATABASE_URL` | local Postgres | SQLAlchemy URL |
| `PACTEUS_REDIS_URL` | unset | Enables cross-process event fan-out and locks |
| `PACTEUS_LLM_BACKEND` | _(from Settings)_ | Default vendor: `lmstudio`, `ollama`, `openai`, `anthropic`, `gemini`, `mistral`, `openrouter`, `groq` |
| `PACTEUS_OPENAI_API_KEY` / `_ANTHROPIC_` / `_GEMINI_` / `_MISTRAL_` / `_OPENROUTER_` / `_GROQ_` | – | Vendor keys. Win over a key saved in Settings |
| _(Settings → Voice)_ | local Whisper `base` | Speech-to-text engine, model, language; stored in the database, see [VOICE.md](VOICE.md) |
| _(Settings → Voice → Voice output)_ | Piper `en_US-lessac-medium`, speak after voice messages | Text-to-speech engine, voice, when to speak; `PACTEUS_VOICE_DIR` sets where Piper voices are stored |
| _(Settings → Screen assistant)_ | control Off, vision = chat model, 10 retries, integrations on | Desktop control level, vision model, retries before giving up, app integrations ([INTEGRATIONS.md](INTEGRATIONS.md)); see [SCREEN_ASSISTANT.md](SCREEN_ASSISTANT.md) |
| `PACTEUS_LLM_BASE_URL` / `_API_KEY` / `_MODEL` | LM Studio / `qwen3.5-4b` | LM Studio defaults |
| `PACTEUS_ENABLE_LOCAL_COLLECTORS` | `false` | Server polls ActivityWatch/Screenpipe itself (same-machine setups) |
| `PACTEUS_ENABLE_BACKGROUND_LOOPS` | `true` | Reminder / planner loops |

Server: `PACTEUS_CHAT_ENGINE` is `agent` (default, [AGENT.md](AGENT.md)) or `legacy` (the old fixed pipeline). `PACTEUS_MCP_DIR` is where unpacked MCP extensions (`.mcpb`) go (default `~/.local/share/pacteus/mcp-bundles`; see [MCP.md](MCP.md)). `PACTEUS_INTEGRATIONS_DIR` is where your own app integration files live (default `~/.config/pacteus/integrations/`). Desktop client screen assistant: `PACTEUS_SCREENPIPE_URL` (default `http://127.0.0.1:3030`), `SCREENPIPE_API_KEY`, `PACTEUS_OVERLAY_HINT` (`dock` default, or `notification` / `utility` / `normal` if the cursor window misbehaves on your compositor), `PACTEUS_OVERLAY_DEBUG_BG=1` (paint the overlay opaque to see its shapes). Backend: `PACTEUS_SCREEN_DEBUG=1` saves the last screenshot with the model's first guess and the checked spot to `~/.cache/pacteus/screen-debug/`.

Desktop client: `PACTEUS_API_URL` and `PACTEUS_API_TOKEN` override `~/.config/pacteus/server.json`, which the in-app connect screen writes.

Mobile: you enter the server URL and token on first launch. Cleartext HTTP is allowed so a LAN/Tailscale server works; use HTTPS for anything public.

## How the shared UI works (read before editing views)

The views were ported from a Tailwind/Next.js app and keep their Tailwind class names. `packages/app/src/ui/primitives.tsx` provides
`View`, `Text`, `Pressable`, `ScrollView`, `TextInput`, `Select`, `Modal` … that behave like the web elements the classes were written for
(strings auto-wrapped in `Text`, `flex` defaults to row, `space-*` → `gap-*`, simple CSS-grid emulation).

- Import UI components from `../ui`, never from `react-native` directly (except platform APIs like `Platform`).
- Classes assembled at runtime (e.g. `` `gap-${n}` ``) are invisible to Tailwind: add them to the safelist in `packages/app/tailwind.preset.js`.
- Platform differences go behind `packages/app/src/lib/*` (`native.ts` = Tauri bridge, `files.ts`, `clipboard.ts`).
- Not supported on native: `divide-y`, CSS `grid` beyond the emulated cases, drag-resize in the calendar.

## Troubleshooting

- *Connect screen says "This server needs an API token"* – the server has `PACTEUS_API_TOKEN` set; enter it.
- *"The server rejected the saved token"* – the token changed server-side; re-enter it.
- *Desktop agent shows `unauthorized`* – fix `~/.config/pacteus/server.json` (or the connect screen); it recovers on the next config change, no restart.
- *Tailwind class has no effect on one platform* – see the safelist note above.
- *`expo install` fails in a restricted network* – use the versions in `node_modules/expo/bundledNativeModules.json`.
