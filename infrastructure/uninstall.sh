#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Pacteus Idempotent Uninstaller (Linux)
# Safely stops and removes user-space Pacteus (and legacy Pacteus) units,
# launchers, symlinks, and installed collector tools. User databases/config are
# preserved by default unless --purge-data is passed.
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_ROOT="${PACTEUS_INSTALL_ROOT:-${PERSONAL_OS_INSTALL_ROOT:-${HOME}/.local/share/pacteus}}"
BIN_DIR="${PACTEUS_BIN_DIR:-${PERSONAL_OS_BIN_DIR:-${HOME}/.local/bin}}"
SYSTEMD_DIR="${PACTEUS_SYSTEMD_DIR:-${PERSONAL_OS_SYSTEMD_DIR:-${HOME}/.config/systemd/user}}"
AUTOSTART_DIR="${PACTEUS_AUTOSTART_DIR:-${PERSONAL_OS_AUTOSTART_DIR:-${HOME}/.config/autostart}}"
APPLICATIONS_DIR="${PACTEUS_APPLICATIONS_DIR:-${PERSONAL_OS_APPLICATIONS_DIR:-${HOME}/.local/share/applications}}"

DRY_RUN=false
KEEP_COLLECTORS=false
PURGE_BUILD=false
PURGE_DATA=false

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]
  --dry-run             Show planned actions without deleting anything
  --keep-collectors     Keep ActivityWatch & Screenpipe binaries in install root
  --purge-build         Remove backend/.venv, node_modules, .next, dist, target
  --purge-data          Remove local SQLite DBs (backend/data/*.db*) and ~/.config/pacteus
  --install-root DIR    Override collector/tool install root (default: ~/.local/share/pacteus)
  --bin-dir DIR         Override user binary symlink dir (default: ~/.local/bin)
  --systemd-dir DIR     Override systemd user unit dir (default: ~/.config/systemd/user)
  --autostart-dir DIR   Override XDG autostart dir (default: ~/.config/autostart)
  --applications-dir DIR Override .desktop launcher dir (default: ~/.local/share/applications)
  -h, --help            Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --keep-collectors) KEEP_COLLECTORS=true; shift ;;
    --purge-build) PURGE_BUILD=true; shift ;;
    --purge-data) PURGE_DATA=true; shift ;;
    --install-root) INSTALL_ROOT="$2"; shift 2 ;;
    --bin-dir) BIN_DIR="$2"; shift 2 ;;
    --systemd-dir) SYSTEMD_DIR="$2"; shift 2 ;;
    --autostart-dir) AUTOSTART_DIR="$2"; shift 2 ;;
    --applications-dir) APPLICATIONS_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

log_ok()   { echo "[OK]      $*"; }
log_act()  { echo "[APPLY]   $*"; }
log_plan() { echo "[DRY-RUN] $*"; }

remove_path() {
  local target="$1"
  if [[ ! -e "$target" && ! -L "$target" ]]; then
    log_ok "Already absent: $target"
    return 0
  fi
  if $DRY_RUN; then
    log_plan "Would remove: $target"
    return 0
  fi
  rm -rf "$target"
  log_act "Removed: $target"
}

stop_services() {
  local units=(
    pacteus-screenpipe.service
    pacteus-aw-watcher.service
    pacteus-activitywatch.service
    pacteus-desktop.service
    pacteus-temporal-worker.service
    pacteus-backend.service
    personal-os-screenpipe.service
    personal-os-aw-watcher.service
    personal-os-activitywatch.service
    personal-os-temporal-worker.service
    personal-os-backend.service
  )

  if [[ "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]] && command -v systemctl >/dev/null 2>&1; then
    for u in "${units[@]}"; do
      if systemctl --user is-active --quiet "$u" 2>/dev/null || systemctl --user is-enabled --quiet "$u" 2>/dev/null; then
        if $DRY_RUN; then
          log_plan "Would stop & disable systemd user unit: $u"
        else
          systemctl --user disable --now "$u" >/dev/null 2>&1 || true
          log_act "Stopped & disabled: $u"
        fi
      fi
    done
  fi

  local any_removed=false
  for u in "${units[@]}"; do
    local p="${SYSTEMD_DIR}/${u}"
    if [[ -e "$p" || -L "$p" ]]; then
      remove_path "$p"
      any_removed=true
    else
      log_ok "Already absent: $p"
    fi
  done

  if $any_removed && ! $DRY_RUN && [[ "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]] && command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
    log_act "Reloaded systemd --user daemon"
  fi
}

main() {
  echo "=== Pacteus Idempotent Uninstaller ==="
  stop_services

  remove_path "${AUTOSTART_DIR}/pacteus-companion.desktop"
  remove_path "${AUTOSTART_DIR}/personal-os-companion.desktop"
  remove_path "${APPLICATIONS_DIR}/pacteus.desktop"
  remove_path "${APPLICATIONS_DIR}/personal-os.desktop"

  for bin_name in pacteus pacteus-companion personal-os personal-os-companion activitywatch aw-tauri aw-qt aw-server screenpipe; do
    remove_path "${BIN_DIR}/${bin_name}"
  done

  if $KEEP_COLLECTORS; then
    log_ok "Keeping collectors in ${INSTALL_ROOT} (--keep-collectors)"
    remove_path "${INSTALL_ROOT}/icons"
  else
    remove_path "${INSTALL_ROOT}"
  fi

  if $PURGE_BUILD; then
    for build_path in \
      "${REPO_ROOT}/backend/.venv" \
      "${REPO_ROOT}/node_modules" \
      "${REPO_ROOT}/apps/web/node_modules" \
      "${REPO_ROOT}/apps/web/dist" \
      "${REPO_ROOT}/apps/mobile/node_modules" \
      "${REPO_ROOT}/apps/mobile/dist" \
      "${REPO_ROOT}/apps/desktop/node_modules" \
      "${REPO_ROOT}/apps/desktop/dist" \
      "${REPO_ROOT}/apps/desktop/src-tauri/target"; do
      remove_path "$build_path"
    done
  else
    log_ok "Preserved build caches (pass --purge-build to remove venv/node_modules/target)"
  fi

  if $PURGE_DATA; then
    remove_path "${HOME}/.config/pacteus"
    remove_path "${HOME}/.config/personal-os"
    if [[ -d "${REPO_ROOT}/backend/data" ]]; then
      for dbf in "${REPO_ROOT}/backend/data"/*.db*; do
        [[ -e "$dbf" ]] && remove_path "$dbf"
      done
    fi
  else
    log_ok "Preserved local user data & DBs (pass --purge-data to delete)"
  fi

  echo "=== Done ==="
}

main
