# Deployment

Two supported ways to run the server. Both serve the API and the web UI on port **18420**.

## A. This workstation (systemd user services) – `infrastructure/install.sh`

For a single machine that also runs the desktop app and collectors. Idempotent: re-run any time.

```bash
infrastructure/install.sh --dry-run     # preview
infrastructure/install.sh               # install / reconcile
```

It creates: the backend venv and DB migrations, the JS workspace install, the desktop binary (`~/.local/bin/pacteus`), ActivityWatch and
Screenpipe, the web export, and these `systemd --user` units: `pacteus-backend`, `pacteus-desktop`, `pacteus-temporal-worker`.
It also generates `~/.config/pacteus/server.env` (API token, mode 600) and `~/.config/pacteus/server.json` (the desktop app's connection).

**Start automatically.** The installer enables and starts `pacteus-backend`, `pacteus-desktop`, `pacteus-activitywatch`,
`pacteus-aw-watcher` and `pacteus-screenpipe` for you (`--no-startup` to skip). systemd user services start when you **log in**; the
desktop app, ActivityWatch and Screenpipe need your graphical session, so they cannot run earlier. The installer also turns on
*linger* (`loginctl enable-linger`, `--no-linger` to skip) so the **backend starts at boot** and a phone can reach it before you log in. For
everything to come up right at boot, enable automatic login in GNOME (Settings → System → Users).
Screenpipe running does not mean Pacteus reads it: that still needs the `observe_screen_context` permission in Settings → Permissions.

**Screenpipe footprint.** Pacteus only uses Screenpipe for screen text and window names, so the unit starts it with `--disable-audio`
(no microphone/speaker recording or transcription) and `--disable-telemetry`, but only the flags your installed version supports
(`screenpipe record --help`). Add more with `PACTEUS_SCREENPIPE_EXTRA_ARGS="--fps 0.5 --ignored-windows Bitwarden" bash infrastructure/install.sh`.
Audio it recorded earlier stays in `~/.screenpipe/data` (the `*.mp4` files named after your microphone/speaker); delete them if you want the space back.

```bash
systemctl --user status pacteus-backend pacteus-desktop pacteus-activitywatch pacteus-screenpipe
journalctl --user -u pacteus-backend -f
```

Edit `~/.config/pacteus/server.env` to change settings (e.g. `PACTEUS_BIND_HOST=0.0.0.0`, LLM URL), then `systemctl --user restart pacteus-backend`.
`infrastructure/uninstall.sh` removes the units and installed tools (user data is kept unless you ask otherwise).

## B. A server (Docker Compose)

```bash
cp infrastructure/.env.example infrastructure/.env     # set PACTEUS_API_TOKEN (python3 -c "import secrets;print(secrets.token_urlsafe(32))")
docker compose -f infrastructure/docker-compose.yml up -d --build
```

Services: `backend` (API + web UI, built by the root `Dockerfile`), `postgres` (pgvector), `redis`, `temporal`. Databases/redis/temporal are bound to
`127.0.0.1` only. The LLM endpoint must be reachable from the container (`PACTEUS_LLM_BASE_URL`).

Run a Temporal worker and database backups yourself for production:
`docker compose exec postgres pg_dump -U personal_os personal_os > backup.sql`.

## HTTPS

The token travels in a header; put TLS in front of any server that is not on localhost/Tailscale. Caddy example:

```
pacteus.example.com {
    reverse_proxy 127.0.0.1:18420
}
```

WebSockets (`/api/v1/events/ws`, `/api/v1/ingest/ws`) pass through unchanged. Clients then use `https://pacteus.example.com`.

## Connecting clients

| Client | How |
|---|---|
| Browser | open the server URL, enter the token |
| Desktop | env `PACTEUS_API_URL` / `PACTEUS_API_TOKEN`, or the connect screen (persisted to `server.json`) |
| Mobile | enter URL + token on first launch (LAN/Tailscale over HTTP is allowed) |

## Installer options (Linux / Windows)

`infrastructure/install.sh --help` lists everything. Common flags: `--dry-run`, `--skip-collectors`, `--skip-backend`, `--skip-node`,
`--skip-tauri-build`, `--skip-system-deps`, `--install-rust` (installs rustup if missing), `--with-system-deps` (installs the Tauri Linux headers).
Windows: `.\infrastructure\install.ps1 -DryRun`, then `.\infrastructure\install.ps1`.
Run `tools/doctor.sh` first to see what is missing on a machine.

## Choosing the AI model

Open **Settings → AI model** in any client to pick LM Studio, Ollama, OpenAI, Claude, Gemini, Mistral, OpenRouter or Groq, the
list of models your account can use appears as soon as the vendor is reachable (if it is not, model and memory settings stay disabled
until it is). Changes apply immediately. Keys are write-only: stored on the server, never returned by the API, never logged or
exported. Alternatively set `PACTEUS_LLM_BACKEND` and `PACTEUS_<VENDOR>_API_KEY` in `server.env` (these take priority).

Hosted vendors receive your prompts, which can include activity context. Keep LM Studio or Ollama if that is not acceptable.
`localhost` in an endpoint means the server, not the device you are using.

### Tuning for the chat model (local models)

Local chat models (LM Studio, Ollama) differ in ways that decide whether Pacteus's answers are right and how fast they arrive: whether the
server can enforce a JSON schema or the model does better when the schema is described in the prompt, whether it "thinks out loud" for hundreds
of tokens before answering, and which sampling keeps its prose clean (Unsloth's Gemma and Qwen builds want different values). Instead of
configuring each model by hand, Pacteus **measures the model once** with a slice of its own benchmark (intent routing and commitment
extraction cases, plus a few plain-language replies; about 40 calls) and keeps what scored best. Settings → AI model → **Tune for this model**
(local models are measured automatically the first time they are used), or `bash tools/tune-model.sh text` (prints the findings).

It decides, per provider and model:

- **Structured output**: enforced by the server (default) or checked by Pacteus. The faster mode is adopted only if it is clearly faster and no less accurate.
- **Do not think out loud**: sent only if the model spends many tokens before answering and the switch cuts them without losing accuracy.
- **Sampling** for plain replies: the model family's recommended values, the app default or neutral values, whichever gave clean answers (no leaked markup, loops or off-language text). JSON answers always stay deterministic.
- **Token limits** sized to the answers the model actually gives.

Hosted vendors are never changed. The result is stored on the server (`llm_config.text_profiles`), applies immediately, and **Forget** or
**Adapt automatically: Off** returns to the defaults. API: `GET/POST/DELETE /api/v1/llm/tune`, `POST /api/v1/llm/tune/cancel`.

**Memory search does not use the chat vendor.** The server embeds memories itself with a small built-in model (default Nomic Embed v1.5,
about 130 MB, downloaded the first time or from Settings → AI model → Memory search), so LM Studio is only needed for chat and Claude, OpenAI, etc.
need nothing extra. Pick another built-in model, a vendor's embedding API, or turn it off there.


## Diagnostics from the app

Settings → Diagnostics can run `tools/doctor.sh` and `tools/diagnose.sh` on the server (only these two, one at a time, 120 s limit) and shows their output. The server finds the repo through `PACTEUS_REPO_ROOT` (set it in `server.env` if the backend runs from a different checkout).
