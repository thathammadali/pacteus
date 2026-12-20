#!/usr/bin/env bash
# Read-only health check of a Pacteus workstation: prerequisites, services, config. Changes nothing.
#   tools/doctor.sh
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG="${PACTEUS_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/pacteus}"
CARGO_OFF_PATH=false
if ! command -v cargo >/dev/null 2>&1 && [[ -x "$HOME/.cargo/bin/cargo" ]]; then CARGO_OFF_PATH=true; fi
[[ -d "$HOME/.cargo/bin" ]] && PATH="$HOME/.cargo/bin:$PATH"
[[ -s "$HOME/.nvm/nvm.sh" ]] && source "$HOME/.nvm/nvm.sh" >/dev/null 2>&1
ok=0; bad=0
row() { # status label detail
  case "$1" in ok) printf '  [ ok ] %-26s %s\n' "$2" "$3"; ok=$((ok+1));;
               warn) printf '  [warn] %-26s %s\n' "$2" "$3";;
               *) printf '  [FAIL] %-26s %s\n' "$2" "$3"; bad=$((bad+1));; esac; }
have() { command -v "$1" >/dev/null 2>&1; }

echo "Pacteus doctor — $ROOT"
echo "Toolchain"
have node && row ok node "$(node -v)" || row fail node "missing (need 22+)"
have npm  && row ok npm "$(npm -v)" || row fail npm missing
have python3 && row ok python3 "$(python3 -V 2>&1)" || row fail python3 missing
$CARGO_OFF_PATH && row warn cargo 'installed but not on your PATH: run  echo '"'"'export PATH="$HOME/.cargo/bin:$PATH"'"'"' >> ~/.bashrc  then open a new terminal'
have cargo && row ok cargo "$(cargo --version)" || row warn cargo "missing — needed only for the desktop app (infrastructure/install.sh --install-rust)"
have pkg-config && pkg-config --exists webkit2gtk-4.1 && row ok webkit2gtk-4.1 "dev headers present" || row warn webkit2gtk-4.1 "missing — needed for the desktop build"
have docker && row ok docker "$(docker --version | cut -d, -f1)" || row warn docker "not installed (only needed for the Docker deployment)"

echo "Services"
if have pg_isready; then pg_isready -q -h 127.0.0.1 -p 5432 && row ok postgres "accepting connections on :5432" || row fail postgres "not running on 127.0.0.1:5432"
else (exec 3<>/dev/tcp/127.0.0.1/5432) 2>/dev/null && row ok postgres "port 5432 open" || row fail postgres "nothing on 127.0.0.1:5432"; fi
if have psql; then
  PGPASSWORD=personal_os_dev psql -h 127.0.0.1 -U personal_os -d personal_os -Atc "select extname from pg_extension where extname='vector'" 2>/dev/null | grep -q vector \
    && row ok "pgvector / db personal_os" "extension installed" || row warn "pgvector / db personal_os" "db or 'vector' extension not found (default credentials personal_os/personal_os_dev)"
fi
(exec 3<>/dev/tcp/127.0.0.1/6379) 2>/dev/null && row ok redis ":6379 open" || row warn redis "not running (optional: falls back to in-memory)"
curl -sf -m 2 http://127.0.0.1:1234/v1/models >/dev/null && row ok "LLM (LM Studio)" ":1234 answering" || row warn "LLM (LM Studio)" "nothing on :1234 — chat/agent features need an LLM server"
curl -sf -m 2 http://127.0.0.1:5600/api/0/info >/dev/null && row ok activitywatch ":5600 answering" || row warn activitywatch "not running"
curl -sf -m 2 http://127.0.0.1:3030/health >/dev/null && row ok screenpipe ":3030 answering" || row warn screenpipe "not running (optional, opt-in)"

echo "Pacteus"
H="$(curl -sf -m 3 http://127.0.0.1:18420/api/v1/health)" \
  && row ok "server :18420" "$(echo "$H" | python3 -c 'import sys,json;d=json.load(sys.stdin);print("auth_required=%s"%d.get("auth_required"))' 2>/dev/null)" \
  || row warn "server :18420" "not running (systemctl --user start pacteus-backend)"
[[ -f "$CFG/server.env" ]] && grep -q '^PACTEUS_API_TOKEN=.' "$CFG/server.env" && row ok "API token" "$CFG/server.env ($(stat -c %a "$CFG/server.env"))" || row warn "API token" "not generated yet (run infrastructure/install.sh)"
[[ -f "$CFG/server.json" ]] && row ok "desktop connection" "$CFG/server.json" || row warn "desktop connection" "missing"
[[ -f "$ROOT/apps/web/dist/index.html" ]] && row ok "web build" "apps/web/dist" || row warn "web build" "missing (npm run web:build)"
[[ -x "$ROOT/backend/.venv/bin/python" ]] && row ok "backend venv" "backend/.venv" || row warn "backend venv" "missing"
[[ -d "$ROOT/node_modules" ]] && row ok "node_modules" "workspace installed" || row warn "node_modules" "run npm install"
[[ -x "$HOME/.local/bin/pacteus" ]] && row ok "desktop binary" "~/.local/bin/pacteus" || row warn "desktop binary" "not built"
for u in pacteus-backend pacteus-desktop pacteus-temporal-worker; do
  s="$(systemctl --user is-active $u 2>/dev/null)"; e="$(systemctl --user is-enabled $u 2>/dev/null)"
  [[ "$s" == active ]] && row ok "$u" "active ($e)" || row warn "$u" "${s:-unknown} (${e:-not installed})"
done
echo "Memory search"
if [[ -x "$ROOT/backend/.venv/bin/python" ]]; then
  "$ROOT/backend/.venv/bin/python" -c 'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec("fastembed") else 1)' 2>/dev/null \
    && row ok "built-in embeddings" "fastembed installed (model downloads from Settings > AI model)" \
    || row fail "built-in embeddings" "fastembed missing: backend/.venv/bin/pip install fastembed (memory search is keyword-only without it)"
fi
echo "Voice input / output"
if [[ -x "$ROOT/backend/.venv/bin/python" ]]; then
  "$ROOT/backend/.venv/bin/python" -c 'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec("faster_whisper") else 1)' 2>/dev/null \
    && row ok "local Whisper" "faster-whisper installed (model downloads from Settings > Voice)" \
    || row warn "local Whisper" "faster-whisper not installed: backend/.venv/bin/pip install faster-whisper (or use a cloud engine)"
  "$ROOT/backend/.venv/bin/python" -c 'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec("piper_tts") or importlib.util.find_spec("piper") else 1)' 2>/dev/null \
    && row ok "local speech" "piper-tts installed (voices download from Settings > Voice)" \
    || row warn "local speech" "piper-tts not installed: backend/.venv/bin/pip install piper-tts (or use a cloud engine)"
fi
if pkg-config --exists alsa 2>/dev/null; then row ok "alsa headers" "needed to build the microphone code"; else row warn "alsa headers" "missing: sudo apt install libasound2-dev"; fi
if [[ -n "${XDG_RUNTIME_DIR:-}" ]]; then VSOCK="$XDG_RUNTIME_DIR/pacteus-voice.sock"; else VSOCK="/tmp/pacteus-${USER:-user}/voice.sock"; fi
[[ -S "$VSOCK" ]] && row ok "voice trigger" "app is listening ($VSOCK)" || row warn "voice trigger" "app not running or older build (no $VSOCK)"
if command -v gsettings >/dev/null 2>&1; then
  gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings 2>/dev/null | grep -q pacteus-voice \
    && row ok "GNOME hotkey" "bound (tools/bind-voice-hotkey.sh)" \
    || row warn "GNOME hotkey" "not bound: bash tools/bind-voice-hotkey.sh (needed on Wayland)"
fi
echo "Screen assistant"
SPH="$(curl -fsS -m 3 "${PACTEUS_SCREENPIPE_URL:-http://127.0.0.1:3030}/health" 2>/dev/null || true)"
if [[ -z "$SPH" ]]; then
  row warn "screenpipe" "not answering on :3030 (the assistant will use its own screenshots): systemctl --user enable --now pacteus-screenpipe ; journalctl --user -u pacteus-screenpipe -n 30"
else
  SPV="$(printf '%s' "$SPH" | python3 -c 'import json,sys
h=json.load(sys.stdin)
bad=[r.get("code","?") for r in h.get("unhealthy_reasons",[]) if r.get("subsystem")=="vision"]
if h.get("vision_db_write_stalled") or bad: print(", ".join(bad) or "screen writes stalled")' 2>/dev/null || true)"
  if [[ -z "$SPV" ]]; then row ok "screenpipe" "answering and capturing the screen"; \
  else row warn "screenpipe screen capture" "broken ($SPV): the assistant falls back to its own screenshots. On GNOME Wayland try: systemctl --user restart pacteus-screenpipe"; fi
fi
if command -v gdbus >/dev/null 2>&1; then
  gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop --method org.freedesktop.DBus.Properties.Get org.freedesktop.portal.Screenshot version >/dev/null 2>&1 \
    && row ok "screenshot portal" "available (fallback eyes for the assistant)" \
    || row warn "screenshot portal" "not available: install xdg-desktop-portal-gnome, or grim / spectacle / gnome-screenshot"
fi
if [[ -n "${DISPLAY:-}" ]]; then row ok "on-screen cursor" "X display available (drawn through XWayland on Wayland)"; else row warn "on-screen cursor" "no DISPLAY: the cursor cannot be drawn, Pacteus will describe steps in words"; fi
if command -v gdbus >/dev/null 2>&1; then
  rdv="$(gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop --method org.freedesktop.DBus.Properties.Get org.freedesktop.portal.RemoteDesktop version 2>/dev/null | grep -o 'uint32 [0-9]*' | grep -o '[0-9]*$')"
  if [[ -z "$rdv" ]]; then row warn "desktop portal" "no RemoteDesktop portal: install xdg-desktop-portal-gnome (or use xdotool / ydotool)"; \
  elif [[ "$rdv" -ge 2 ]]; then row ok "desktop portal" "RemoteDesktop v$rdv (can remember the approval)"; \
  else row warn "desktop portal" "RemoteDesktop v$rdv cannot remember approval: you would be asked every session (use ydotool/xdotool)"; fi
fi
for t in xdotool ydotool; do command -v "$t" >/dev/null 2>&1 && row ok "$t" "installed (no approval dialog)" || row warn "$t" "not installed (optional fallback)"; done
if command -v gsettings >/dev/null 2>&1; then
  gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings 2>/dev/null | grep -q pacteus-assist \
    && row ok "assistant hotkey" "bound (tools/bind-assist-hotkey.sh)" \
    || row warn "assistant hotkey" "not bound: bash tools/bind-assist-hotkey.sh (needed on Wayland)"
fi
echo; echo "$ok ok, $bad failing"; exit $((bad>0))
