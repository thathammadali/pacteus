#!/usr/bin/env bash
# Measure the screen assistant's vision model and print what was found (the same thing as Settings > Screen assistant > Tune now).
# Usage: bash tools/tune-vision.sh [--forget]      Run it again after changing the vision model in Settings.
set -u
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/pacteus"
BASE="${PACTEUS_API_URL:-http://127.0.0.1:18420}"
TOKEN="${PACTEUS_API_TOKEN:-}"
[[ -z "$TOKEN" && -f "$CFG/server.env" ]] && TOKEN="$(grep -m1 '^PACTEUS_API_TOKEN=' "$CFG/server.env" | cut -d= -f2- | tr -d '"')"
api() { curl -sS -m 30 -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" "$@"; }
j() { python3 -c "import sys,json;d=json.load(sys.stdin);$1" 2>/dev/null; }

if [[ "${1:-}" == "--forget" ]]; then api -X DELETE "$BASE/api/v1/screen/tune"; echo; exit 0; fi

api "$BASE/api/v1/health" >/dev/null || { echo "Pacteus server is not reachable at $BASE (systemctl --user start pacteus-backend)"; exit 1; }
START="$(api -X POST "$BASE/api/v1/screen/tune")"
echo "$START" | grep -q '"state"' || { echo "Could not start: $START"; exit 1; }
echo "Tuning $(echo "$START" | j 'print(d.get("provider","?")+" / "+d.get("model","?"))')  (about 20-30 looks; Ctrl+C stops waiting, the run continues on the server)"
SEEN=0
while :; do
  S="$(api "$BASE/api/v1/screen/tune")"
  STATE="$(echo "$S" | j 'print(d["state"])')"
  echo "$S" | j "
for l in d['lines'][$SEEN:]: print('  '+l)
" 
  SEEN="$(echo "$S" | j 'print(len(d["lines"]))')"
  [[ "$STATE" == "running" ]] || break
  sleep 2
done
echo
echo "State: $STATE"
echo "$S" | j '
if d["error"]: print("Problem:", d["error"])
p=d.get("profile")
if p:
    print("Picture size:", p["max_side"], "px | output:", p["format"], "| positions:", p["coords"], "| pointing:", p["pointing"], "| about", p.get("step_s"), "s per step")
    for n in p["notes"]: print(" -", n)
'
