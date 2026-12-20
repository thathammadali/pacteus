#!/usr/bin/env bash
# One-off cleanup after the move to the Expo/React Native monorepo.
# Removes the old Next.js sources and stale build output, installs the GitHub Actions workflows and fixes script permissions. Review, then run from anywhere:
#   bash tools/cleanup-legacy.sh
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
rm -rfv \
  apps/web/src apps/web/.next apps/web/out apps/web/node_modules \
  apps/web/next.config.ts apps/web/next-env.d.ts apps/web/postcss.config.mjs \
  apps/web/package-lock.json apps/web/eslint.config.mjs \
  apps/desktop/package-lock.json apps/desktop/node_modules apps/desktop/dist
# CI workflows ship in infrastructure/ci/ (tools cannot write into .github/); put them where GitHub looks.
mkdir -p .github/workflows && cp -v infrastructure/ci/*.yml .github/workflows/
chmod +x infrastructure/*.sh infrastructure/autostart/*.sh infrastructure/scripts/*.sh tools/*.sh 2>/dev/null || true
echo
echo "Done. Now run:  npm install   (at $ROOT)"
echo "Then:           npm run web:build && npm run desktop:build"
