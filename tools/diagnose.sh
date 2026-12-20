#!/usr/bin/env bash
# Collects what is needed to debug a local Pacteus install into ./diagnose-report.txt (no secrets: tokens and keys are redacted).
#   bash tools/diagnose.sh
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG="${PACTEUS_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/pacteus}"
OUT="$ROOT/diagnose-report.txt"
TOKEN="$(grep -s '^PACTEUS_API_TOKEN=' "$CFG/server.env" | head -1 | cut -d= -f2-)"
BASE="http://127.0.0.1:18420"
redact() { sed -E 's/(Bearer )[A-Za-z0-9._~+\/=-]+/\1<redacted>/g; s/(sk-|AIza|key=)[A-Za-z0-9._-]{8,}/\1<redacted>/g' ; }
curl_() { curl -s -m 8 -H "Authorization: Bearer $TOKEN" "$@"; }
{
echo "== Pacteus diagnose $(date -Is)"
echo "repo: $ROOT  commit: $(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo n/a)"
echo
echo "== services"
for u in pacteus-backend pacteus-desktop; do
  printf '%s: %s since %s\n' "$u" "$(systemctl --user is-active $u 2>&1)" "$(systemctl --user show $u -p ActiveEnterTimestamp --value 2>&1)"
done
systemctl --user show pacteus-backend -p ExecStart -p WorkingDirectory -p MainPID 2>&1 | cut -c1-300
echo
echo "== code on disk vs code running"
echo "voice routes file: $(ls -l "$ROOT/backend/app/api/routes/voice.py" 2>&1 | awk '{print $6,$7,$8,$9}')"
echo "tts module:        $(ls -l "$ROOT/backend/app/voice/tts.py" 2>&1 | awk '{print $6,$7,$8,$9}')"
echo "stt in openapi (running server): $(curl_ $BASE/openapi.json | grep -o '/api/v1/stt/transcribe' | head -1 || true)"
echo "tts in openapi (running server): $(curl_ $BASE/openapi.json | grep -o '/api/v1/tts/speak' | head -1 || true)"
echo "POST /api/v1/stt/transcribe (empty body) -> HTTP $(curl_ -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: audio/wav' --data-binary '' $BASE/api/v1/stt/transcribe)   (405 = server is running OLD code)"
echo "GET  /api/v1/stt/config -> HTTP $(curl_ -o /dev/null -w '%{http_code}' $BASE/api/v1/stt/config)"
echo "installed package: $("$ROOT/backend/.venv/bin/pip" show pacteus-backend 2>/dev/null | grep -E '^(Version|Editable project location)' | tr '\n' ' ')"
echo
echo "== desktop connection"
echo "server.json api_base: $(grep -s api_base "$CFG/server.json" | tr -d ' ,')"
echo
echo "== AI model settings (keys are never returned)"
curl_ $BASE/api/v1/llm/config | head -c 1500; echo
echo "LM Studio models:"; curl -s -m 4 http://127.0.0.1:1234/v1/models | head -c 600; echo
echo
echo "== voice input (STT)"
echo "stt config:"; curl_ $BASE/api/v1/stt/config | head -c 900; echo
python3 - "$BASE" "$TOKEN" <<'PY' 2>&1 | head -c 900
import sys, io, wave, urllib.request, urllib.error
base, token = sys.argv[1], sys.argv[2]
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\x00\x00" * 16000)  # 1 s of silence
req = urllib.request.Request(base + "/api/v1/stt/transcribe", data=buf.getvalue(), method="POST",
                             headers={"Content-Type": "audio/wav", "Authorization": "Bearer " + token})
try:
    with urllib.request.urlopen(req, timeout=120) as r:
        print("transcribe(silence) -> HTTP", r.status, r.read()[:300].decode("utf8", "replace"))
except urllib.error.HTTPError as e:
    print("transcribe(silence) -> HTTP", e.code, e.read()[:400].decode("utf8", "replace"))
except Exception as e:
    print("transcribe(silence) failed:", e)
PY
echo "faster-whisper in backend venv: $("$ROOT/backend/.venv/bin/python" -c 'import faster_whisper,sys;print(faster_whisper.__version__)' 2>&1 | tail -1)"
echo "pacteus processes (more than one desktop app = hotkey/socket fights):"; pgrep -a -f 'pacteus' | grep -v diagnose | cut -c1-160
echo "voice socket: $(ls "${XDG_RUNTIME_DIR:-/tmp}"/pacteus-voice.sock /tmp/pacteus-*/voice.sock 2>&1 | head -2 | tr '\n' ' ')"
echo "microphones:"; (pactl list short sources 2>/dev/null || wpctl status 2>/dev/null | sed -n '/Sources:/,/Filters:/p') | cut -c1-160 | head -12
echo "programs currently recording from a microphone:"; pactl list source-outputs 2>/dev/null | grep -E "application.name|Source Output #|Corked" | head -12
echo "screenpipe command line: $(systemctl --user show pacteus-screenpipe -p ExecStart --value 2>&1 | grep -o 'argv\[\]=[^;]*' | head -1)"
echo "desktop app log (voice / audio / assistant, last 40):"
journalctl --user -u pacteus-desktop -n 400 --no-pager 2>&1 | grep -iE "voice|audio|cpal|alsa|microphone|stt|assist|panic|overlay" | tail -40 | cut -c1-300
echo
echo "== backend log (last 120 relevant lines)"
journalctl --user -u pacteus-backend -n 400 --no-pager 2>&1 | grep -iE "error|warn|structured|trace|exception|rejected|llm|provider|stt|tts|405|500|screen vision" | tail -120 | cut -c1-400
} 2>&1 | redact > "$OUT"
echo "Wrote $OUT  (secrets redacted). Tell Claude it is ready."
