#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
echo "=== Pacteus Activity Collectors Status ==="

if curl -sf --max-time 2 http://localhost:5600/api/0/info >/dev/null 2>&1; then
  echo "[OK] ActivityWatch running at http://localhost:5600"
elif command -v aw-qt >/dev/null 2>&1 || [[ -x "${HOME}/.local/share/pacteus/activitywatch/aw-qt" ]]; then
  echo "[INSTALLED] ActivityWatch installed (not running yet — start with aw-qt or systemctl --user start pacteus-activitywatch)"
else
  echo "[NOT INSTALLED] Run: ${REPO_ROOT}/infrastructure/install.sh"
fi

if curl -sf --max-time 2 http://localhost:3030/health >/dev/null 2>&1; then
  echo "[OK] Screenpipe running at http://localhost:3030"
elif command -v screenpipe >/dev/null 2>&1 || [[ -x "${HOME}/.local/bin/screenpipe" ]]; then
  echo "[INSTALLED] Screenpipe installed (opt-in disabled until you grant 'observe_screen_context' permission)"
else
  echo "[NOT INSTALLED] Run: ${REPO_ROOT}/infrastructure/install.sh"
fi
