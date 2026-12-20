#!/usr/bin/env bash
# Check an app integration file without installing it (see docs/INTEGRATIONS.md).
#   bash tools/check-integration.sh path/to/app.yaml
# Prints every problem with its exact place, or a short summary when the file is fine.
set -u
FILE="${1:-}"
[[ -n "$FILE" && -f "$FILE" ]] || { echo "usage: bash tools/check-integration.sh path/to/app.yaml"; exit 2; }
CFG="${XDG_CONFIG_HOME:-$HOME/.config}/pacteus"
BASE="${PACTEUS_API_URL:-http://127.0.0.1:18420}"
TOKEN="${PACTEUS_API_TOKEN:-}"
[[ -z "$TOKEN" && -f "$CFG/server.env" ]] && TOKEN="$(grep -m1 '^PACTEUS_API_TOKEN=' "$CFG/server.env" | cut -d= -f2- | tr -d '"')"
BODY="$(python3 -c 'import json,sys,os;print(json.dumps({"text":open(sys.argv[1],encoding="utf-8").read(),"filename":os.path.basename(sys.argv[1])}))' "$FILE")" || exit 1
OUT="$(curl -sS -m 20 -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "$BODY" "$BASE/api/v1/screen/integrations/check")" \
  || { echo "Pacteus server is not reachable at $BASE (systemctl --user start pacteus-backend)"; exit 1; }
echo "$OUT" | python3 -c '
import json,sys
try: d=json.load(sys.stdin)
except Exception: print("Unexpected answer from the server:", sys.stdin.read()[:300]); sys.exit(1)
if d.get("detail"): print("Server said:", d["detail"]); sys.exit(1)
if d.get("ok"):
    print("OK: %s (%s), %d actions: %s" % (d["name"], d["id"], len(d["actions"]), ", ".join(d["actions"])))
    if d.get("runs_programs"): print("Note: this file starts programs, so it only works after Settings > Screen assistant > \"Let integrations I added myself start programs\" is on.")
    sys.exit(0)
print("Problems:")
for p in d.get("problems", []): print("  -", p)
sys.exit(1)
'
