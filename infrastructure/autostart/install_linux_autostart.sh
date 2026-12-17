#!/usr/bin/env bash
set -euo pipefail

# Least-privilege per-user Linux startup installer (no root required)
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
AUTOSTART_DIR="${HOME}/.config/autostart"

mkdir -p "${SYSTEMD_DIR}" "${AUTOSTART_DIR}"

sed "s|%h/personal_os|${REPO_ROOT}|g" \
  "${REPO_ROOT}/infrastructure/autostart/pacteus-backend.service" \
  > "${SYSTEMD_DIR}/pacteus-backend.service"

cp "${REPO_ROOT}/infrastructure/autostart/pacteus-desktop.service" \
  "${SYSTEMD_DIR}/pacteus-desktop.service"

sed "s|%h/personal_os|${REPO_ROOT}|g" \
  "${REPO_ROOT}/infrastructure/autostart/pacteus-temporal-worker.service" \
  > "${SYSTEMD_DIR}/pacteus-temporal-worker.service"

echo "Installed:"
echo "  - ${SYSTEMD_DIR}/pacteus-backend.service"
echo "  - ${SYSTEMD_DIR}/pacteus-desktop.service"
echo "  - ${SYSTEMD_DIR}/pacteus-temporal-worker.service"
echo ""
echo "Enable background services and companion at login with:"
echo "  systemctl --user daemon-reload"
echo "  systemctl --user enable --now pacteus-backend.service pacteus-desktop.service"
