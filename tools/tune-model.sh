#!/usr/bin/env bash
# Measure a model and print what was found (the same as the "Tune for this model" buttons in Settings).
#   bash tools/tune-model.sh text      the chat model (Settings > AI model): structured output, thinking, sampling
#   bash tools/tune-model.sh vision    the model that sees the screen (Settings > Screen assistant)
#   add --forget to remove what was measured. Run again after changing the model in Settings.
set -u
KIND="${1:-}"; shift || true
case "$KIND" in
  text)   URL_PATH="/api/v1/llm/tune";    UNIT="calls" ;;
  vision) URL_PATH="/api/v1/screen/tune"; UNIT="looks" ;;
  *) echo "usage: bash tools/tune-model.sh text|vision [--forget]"; exit 2 ;;
esac
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/pacteus"
BASE="${PACTEUS_API_URL:-http://127.0.0.1:18420}"
TOKEN="${PACTEUS_API_TOKEN:-}"
[[ -z "$TOKEN" && -f "$CFG/server.env" ]] && TOKEN="$(grep -m1 '^PACTEUS_API_TOKEN=' "$CFG/server.env" | cut -d= -f2- | tr -d '"')"
api() { curl -sS -m 30 -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" "$@"; }
j() { python3 -c "import sys,json;d=json.load(sys.stdin);$1" 2>/dev/null; }

if [[ "${1:-}" == "--forget" ]]; then api -X DELETE "$BASE$URL_PATH"; echo; exit 0; fi

api "$BASE/api/v1/health" >/dev/null || { echo "Pacteus server is not reachable at $BASE (systemctl --user start pacteus-backend)"; exit 1; }
START="$(api -X POST "$BASE$URL_PATH")"
echo "$START" | grep -q '"state"' || { echo "Could not start: $START"; exit 1; }
echo "Tuning the $KIND model: $(echo "$START" | j 'print(d.get("provider","?")+" / "+d.get("model","?"))')  (about 20-40 $UNIT; Ctrl+C stops waiting, the run continues on the server)"
SEEN=0
while :; do
  S="$(api "$BASE$URL_PATH")"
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
    if "structured" in p:
        print("Structured output:", p["structured"], "| do-not-think switch:", p["no_think"], "| sampling:", p["sampling"], "| benchmark:", p["score"])
    else:
        print("Picture size:", p["max_side"], "px | output:", p["format"], "| positions:", p["coords"], "| pointing:", p["pointing"], "| about", p.get("step_s"), "s per step")
    for n in p["notes"]: print(" -", n)
'
