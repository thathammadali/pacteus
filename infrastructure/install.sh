#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Pacteus Idempotent Installer (Linux)
# Installs / reconciles everything with zero manual steps required:
#   - Backend Python venv, dependencies (FastAPI, Pydantic AI, Temporal, pgvector) & Alembic migrations
#   - Next.js Web Dashboard dependencies
#   - Rust/Cargo toolchain (via rustup, if missing) & Linux native dev headers (apt/dnf/pacman)
#   - Tauri 2 Desktop Companion npm deps + release binary (~/.local/bin/pacteus-companion)
#   - ActivityWatch (local activity collector, :5600)
#   - Screenpipe (local screen OCR collector, :3030 — kept disabled until user grants permission)
#   - Per-user systemd services (including pacteus-desktop.service auto-launch)
#
# Re-running this script is strictly idempotent: unchanged files and builds are skipped,
# already-installed collectors are not re-downloaded, and user data is never overwritten.
# ==============================================================================

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_ROOT="${PACTEUS_INSTALL_ROOT:-${PERSONAL_OS_INSTALL_ROOT:-${HOME}/.local/share/pacteus}}"
BIN_DIR="${PACTEUS_BIN_DIR:-${PERSONAL_OS_BIN_DIR:-${HOME}/.local/bin}}"
SYSTEMD_DIR="${PACTEUS_SYSTEMD_DIR:-${PERSONAL_OS_SYSTEMD_DIR:-${HOME}/.config/systemd/user}}"
AUTOSTART_DIR="${PACTEUS_AUTOSTART_DIR:-${PERSONAL_OS_AUTOSTART_DIR:-${HOME}/.config/autostart}}"
APPLICATIONS_DIR="${PACTEUS_APPLICATIONS_DIR:-${PERSONAL_OS_APPLICATIONS_DIR:-${HOME}/.local/share/applications}}"

DRY_RUN=false
SKIP_COLLECTORS=false
SKIP_NODE=false
SKIP_BACKEND=false
INSTALL_RUST=true
WITH_SYSTEM_DEPS=true
BUILD_TAURI=true
SYSTEMD_CHANGED=false
STARTUP=true
LINGER=true

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]
  By default, installs/reconciles backend, Next.js web, Rust + native deps,
  Tauri 2 desktop binary, ActivityWatch, Screenpipe, and user systemd units.

  --dry-run             Show planned actions without modifying files or downloading
  --skip-collectors     Skip ActivityWatch and Screenpipe installation
  --skip-backend        Skip backend venv and Alembic migrations
  --skip-node           Skip web/desktop npm installs and Tauri binary build
  --skip-rust           Skip automatic Rust/Cargo installation if missing
  --skip-system-deps    Skip automatic installation of native Linux dev headers
  --skip-tauri-build    Skip building the Tauri 2 Desktop Companion release binary
  --install-rust        (Default) Install Rust/Cargo via rustup if missing
  --with-system-deps    (Default) Install native Linux dev headers if missing
  --install-root DIR    Override collector/tool install root (default: ~/.local/share/pacteus)
  --bin-dir DIR         Override user binary symlink dir (default: ~/.local/bin)
  --systemd-dir DIR     Override systemd user unit dir (default: ~/.config/systemd/user)
  --no-startup          Install the services but do not enable them at login/boot
  --no-linger           Do not let the backend start at boot (before you log in)
  --autostart-dir DIR   Override XDG autostart dir (default: ~/.config/autostart)
  --applications-dir DIR Override .desktop launcher dir (default: ~/.local/share/applications)
  -h, --help            Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --skip-collectors) SKIP_COLLECTORS=true; shift ;;
    --skip-backend) SKIP_BACKEND=true; shift ;;
    --skip-node) SKIP_NODE=true; shift ;;
    --skip-rust) INSTALL_RUST=false; shift ;;
    --skip-system-deps) WITH_SYSTEM_DEPS=false; shift ;;
    --skip-tauri-build) BUILD_TAURI=false; shift ;;
    --install-rust) INSTALL_RUST=true; shift ;;
    --with-system-deps) WITH_SYSTEM_DEPS=true; shift ;;
    --install-root) INSTALL_ROOT="$2"; shift 2 ;;
    --bin-dir) BIN_DIR="$2"; shift 2 ;;
    --systemd-dir) SYSTEMD_DIR="$2"; shift 2 ;;
    --no-startup) STARTUP=false; shift ;;
    --no-linger) LINGER=false; shift ;;
    --autostart-dir) AUTOSTART_DIR="$2"; shift 2 ;;
    --applications-dir) APPLICATIONS_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

log_ok()   { echo "[OK]      $*"; }
log_act()  { echo "[APPLY]   $*"; }
log_plan() { echo "[DRY-RUN] $*"; }
log_warn() { echo "[WARN]    $*"; }
log_info() { echo "[INFO]    $*"; }

file_hash() {
  sha256sum "$1" | awk '{print $1}'
}

# Writes content from stdin to target path ONLY if target is missing or content differs.
write_if_changed() {
  local target="$1"
  local tmp
  tmp="$(mktemp)"
  cat > "$tmp"

  if [[ -f "$target" ]] && cmp -s "$tmp" "$target"; then
    rm -f "$tmp"
    log_ok "Unchanged: $target"
    return 1
  fi

  if $DRY_RUN; then
    rm -f "$tmp"
    log_plan "Would write/update: $target"
    return 0
  fi

  mkdir -p "$(dirname "$target")"
  mv "$tmp" "$target"
  log_act "Updated: $target"
  return 0
}

ensure_dir() {
  local dir="$1"
  if [[ -d "$dir" ]]; then
    return 0
  fi
  if $DRY_RUN; then
    log_plan "Would create directory: $dir"
  else
    mkdir -p "$dir"
  fi
}

# ------------------------------------------------------------------------------
# 1. Backend Python venv + Dependencies + Alembic Migrations
# ------------------------------------------------------------------------------
install_backend() {
  if $SKIP_BACKEND; then
    log_ok "Skipping backend (--skip-backend)"
    return 0
  fi

  local venv_dir="${REPO_ROOT}/backend/.venv"
  local stamp_file="${venv_dir}/.pacteus_deps.sha256"
  local want_hash
  want_hash="$(file_hash "${REPO_ROOT}/backend/pyproject.toml")"

  if [[ ! -x "${venv_dir}/bin/python" ]]; then
    if $DRY_RUN; then
      log_plan "Would create Python venv at ${venv_dir}"
    else
      log_act "Creating Python venv at ${venv_dir}"
      python3 -m venv "${venv_dir}"
    fi
  else
    log_ok "Backend venv exists: ${venv_dir}"
  fi

  local cur_hash=""
  [[ -f "$stamp_file" ]] && cur_hash="$(cat "$stamp_file")"

  if [[ "$cur_hash" == "$want_hash" ]]; then
    log_ok "Backend dependencies up to date (${want_hash:0:12})"
  else
    if $DRY_RUN; then
      log_plan "Would install backend[dev,dspy] into ${venv_dir}"
    else
      log_act "Installing backend[dev,dspy] dependencies"
      "${venv_dir}/bin/pip" install -q -e "${REPO_ROOT}/backend[dev,dspy]"
      # Local speech-to-text (voice hotkey). Optional: cloud engines work without it.
      if ! "${venv_dir}/bin/pip" install -q -e "${REPO_ROOT}/backend[voice]"; then
        log_warn "Local Whisper (faster-whisper) could not be installed; voice input can still use a cloud engine."
      fi
      # Local text-to-speech (Piper), so Pacteus can read replies aloud. Optional too.
      if ! "${venv_dir}/bin/pip" install -q -e "${REPO_ROOT}/backend[tts]"; then
        log_warn "Local speech (piper-tts) could not be installed; spoken replies can still use a cloud engine."
      fi
      printf '%s' "$want_hash" > "$stamp_file"
    fi
  fi

  if $DRY_RUN; then
    log_plan "Would run alembic upgrade head"
  else
    # The server creates/upgrades its own schema at startup (Base.metadata.create_all +
    # ensure_postgres_schema_upgrades). Alembic is only usable on a database it created itself: a database
    # built by the app has tables but no alembic_version row, and `alembic upgrade head` would fail with
    # "relation ... already exists". Detect that case and leave the schema to the server.
    local db_state
    db_state="$(cd "${REPO_ROOT}/backend" && ./.venv/bin/python - <<'PY' 2>/dev/null || echo unknown
from sqlalchemy import inspect
from app.infrastructure.db import engine
names = set(inspect(engine).get_table_names())
print("alembic" if "alembic_version" in names else ("app-managed" if names else "empty"))
PY
)"
    case "$db_state" in
      app-managed)
        log_ok "Database schema is app-managed (created by the server at startup); skipping Alembic" ;;
      unknown)
        log_warn "Could not inspect the database (is PostgreSQL running with the personal_os database?). Skipping migrations; the server creates its schema on first start." ;;
      *)
        log_act "Applying Alembic database migrations (idempotent)"
        if (cd "${REPO_ROOT}/backend" && ./.venv/bin/alembic upgrade head >/dev/null); then
          log_ok "Database schema at head"
        else
          log_warn "Alembic failed; the server will create any missing tables on startup."
        fi ;;
    esac
  fi
}

# ------------------------------------------------------------------------------
# 2. JS workspace: Expo web UI, Expo mobile app, Tauri 2 desktop client
# ------------------------------------------------------------------------------
install_node_app() {
  local name="$1"
  local dir="$2"
  local stamp_file="${dir}/node_modules/.pacteus_pkg.sha256"
  local want_hash
  want_hash="$(file_hash "${dir}/package.json")"

  local cur_hash=""
  [[ -f "$stamp_file" ]] && cur_hash="$(cat "$stamp_file")"

  if [[ -d "${dir}/node_modules" && "$cur_hash" == "$want_hash" ]]; then
    log_ok "${name} npm dependencies up to date (${want_hash:0:12})"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would run npm install in ${dir}"
  else
    log_act "Installing npm dependencies for ${name}"
    (cd "$dir" && npm install --no-audit --no-fund >/dev/null)
    mkdir -p "${dir}/node_modules"
    printf '%s' "$want_hash" > "$stamp_file"
    log_ok "${name} npm dependencies ready"
  fi
}

# ------------------------------------------------------------------------------
# 3. Rust/Cargo Toolchain & Native Linux Dependencies (Tauri 2 + Screenpipe)
# ------------------------------------------------------------------------------
ensure_rust() {
  [[ -d "${HOME}/.cargo/bin" ]] && export PATH="${HOME}/.cargo/bin:${PATH}"

  local cargo_ver=""
  if command -v cargo >/dev/null 2>&1 && cargo_ver="$(cargo --version 2>/dev/null)"; then
    log_ok "Rust/Cargo present: ${cargo_ver}"
    return 0
  fi

  if ! $INSTALL_RUST; then
    log_ok "Skipping Rust installation (--skip-rust)"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would install/configure Rust stable toolchain via rustup"
    return 0
  fi

  if command -v rustup >/dev/null 2>&1; then
    log_act "Installing/selecting Rust stable toolchain via rustup..."
    rustup toolchain install stable
    rustup default stable
  else
    log_act "Installing Rust toolchain via rustup (non-interactive)..."
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable --no-modify-path
  fi
  export PATH="${HOME}/.cargo/bin:${PATH}"
  log_ok "Rust/Cargo installed: $(cargo --version)"
}

ensure_system_deps() {
  local missing_pkgs=()
  if command -v dpkg >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    for pkg in \
      libwebkit2gtk-4.1-dev \
      librsvg2-dev \
      libsoup-3.0-dev \
      libayatana-appindicator3-dev \
      libssl-dev \
      libxdo-dev \
      libasound2-dev \
      libopenblas0 \
      build-essential \
      pkg-config \
      ffmpeg \
      tesseract-ocr; do
      dpkg -s "$pkg" >/dev/null 2>&1 || missing_pkgs+=("$pkg")
    done
  else
    pkg-config --exists webkit2gtk-4.1 2>/dev/null || missing_pkgs+=(libwebkit2gtk-4.1-dev)
    pkg-config --exists librsvg-2.0 2>/dev/null || missing_pkgs+=(librsvg2-dev)
    pkg-config --exists libsoup-3.0 2>/dev/null || missing_pkgs+=(libsoup-3.0-dev)
    if ! pkg-config --exists ayatana-appindicator3-0.1 2>/dev/null && ! pkg-config --exists appindicator3-0.1 2>/dev/null; then
      missing_pkgs+=(libayatana-appindicator3-dev)
    fi
    pkg-config --exists openssl 2>/dev/null || missing_pkgs+=(libssl-dev)
    pkg-config --exists xdo 2>/dev/null || missing_pkgs+=(libxdo-dev)
    pkg-config --exists alsa 2>/dev/null || missing_pkgs+=(libasound2-dev)
    ldconfig -p 2>/dev/null | grep -q 'libopenblas\.so\.0' || missing_pkgs+=(libopenblas0)
    command -v cc >/dev/null 2>&1 || missing_pkgs+=(build-essential)
    command -v pkg-config >/dev/null 2>&1 || missing_pkgs+=(pkg-config)
    command -v ffmpeg >/dev/null 2>&1 || missing_pkgs+=(ffmpeg)
    command -v tesseract >/dev/null 2>&1 || missing_pkgs+=(tesseract-ocr)
  fi

  if [[ ${#missing_pkgs[@]} -eq 0 ]]; then
    log_ok "Tauri 2 & Screenpipe native Linux dependencies present"
    return 0
  fi

  if ! $WITH_SYSTEM_DEPS; then
    log_ok "Skipping system dependencies (--skip-system-deps)"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would install system dependencies: ${missing_pkgs[*]}"
    return 0
  fi

  local sudo_cmd=""
  if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    if ! sudo -n true 2>/dev/null && [[ ! -t 0 ]]; then
      echo "[ERR] Missing system dependencies (${missing_pkgs[*]}), and sudo requires an interactive terminal. Run in a terminal or pass --skip-system-deps." >&2
      return 1
    fi
    sudo_cmd="sudo"
  fi

  if command -v apt-get >/dev/null 2>&1; then
    log_act "Installing native Linux dependencies via apt-get: ${missing_pkgs[*]}"
    ${sudo_cmd} apt-get update -y
    ${sudo_cmd} apt-get install -y "${missing_pkgs[@]}"
  elif command -v dnf >/dev/null 2>&1; then
    local dnf_pkgs=()
    for p in "${missing_pkgs[@]}"; do
      case "$p" in
        libwebkit2gtk-4.1-dev) dnf_pkgs+=(webkit2gtk4.1-devel) ;;
        librsvg2-dev) dnf_pkgs+=(librsvg2-devel) ;;
        libsoup-3.0-dev) dnf_pkgs+=(libsoup3-devel) ;;
        libayatana-appindicator3-dev) dnf_pkgs+=(libappindicator-gtk3-devel) ;;
        libssl-dev) dnf_pkgs+=(openssl-devel) ;;
        libxdo-dev) dnf_pkgs+=(xdotool-devel) ;;
        libasound2-dev) dnf_pkgs+=(alsa-lib-devel) ;;
        libopenblas0) dnf_pkgs+=(openblas) ;;
        build-essential) dnf_pkgs+=(gcc) ;;
        pkg-config) dnf_pkgs+=(pkgconf-pkg-config) ;;
        ffmpeg) dnf_pkgs+=(ffmpeg) ;;
        tesseract-ocr) dnf_pkgs+=(tesseract) ;;
      esac
    done
    log_act "Installing native Linux dependencies via dnf: ${dnf_pkgs[*]}"
    ${sudo_cmd} dnf install -y "${dnf_pkgs[@]}"
  elif command -v pacman >/dev/null 2>&1; then
    local pac_pkgs=()
    for p in "${missing_pkgs[@]}"; do
      case "$p" in
        libwebkit2gtk-4.1-dev) pac_pkgs+=(webkit2gtk-4.1) ;;
        librsvg2-dev) pac_pkgs+=(librsvg) ;;
        libsoup-3.0-dev) pac_pkgs+=(libsoup3) ;;
        libayatana-appindicator3-dev) pac_pkgs+=(libayatana-appindicator) ;;
        libssl-dev) pac_pkgs+=(openssl) ;;
        libxdo-dev) pac_pkgs+=(xdotool) ;;
        libasound2-dev) pac_pkgs+=(alsa-lib) ;;
        libopenblas0) pac_pkgs+=(openblas) ;;
        build-essential) pac_pkgs+=(base-devel) ;;
        pkg-config) pac_pkgs+=(pkgconf) ;;
        ffmpeg) pac_pkgs+=(ffmpeg) ;;
        tesseract-ocr) pac_pkgs+=(tesseract) ;;
      esac
    done
    log_act "Installing native Linux dependencies via pacman: ${pac_pkgs[*]}"
    ${sudo_cmd} pacman -S --needed --noconfirm "${pac_pkgs[@]}"
  else
    echo "[ERR] Unsupported package manager; install manually: ${missing_pkgs[*]}" >&2
    return 1
  fi
  log_ok "Tauri 2 & Screenpipe native Linux dependencies installed"
}

tauri_source_hash() {
  (
    cd "${REPO_ROOT}"
    find \
      apps/desktop/scripts \
      apps/desktop/src-tauri/Cargo.toml \
      apps/desktop/src-tauri/tauri.conf.json \
      apps/desktop/src-tauri/build.rs \
      apps/desktop/src-tauri/capabilities \
      apps/desktop/src-tauri/src \
      apps/desktop/src-tauri/crates \
      apps/desktop/frontend \
      packages/app/src \
      packages/api/src \
      apps/web/package.json \
      apps/web/app.json \
      apps/web/metro.config.js \
      apps/web/tailwind.config.js \
      apps/web/public \
      -type f 2>/dev/null \
      | LC_ALL=C sort \
      | xargs sha256sum \
      | sha256sum \
      | awk '{print $1}'
  )
}

build_tauri_companion() {
  if ! $BUILD_TAURI || $SKIP_NODE; then
    log_ok "Skipping Tauri 2 binary build"
    return 0
  fi

  local desktop_dir="${REPO_ROOT}/apps/desktop"
  local bin_path="${desktop_dir}/src-tauri/target/release/pacteus-desktop"
  local stamp_file="${desktop_dir}/src-tauri/target/release/.pacteus_tauri.sha256"
  local link_path="${BIN_DIR}/pacteus-companion"
  local alias_path="${BIN_DIR}/pacteus"
  local want_hash
  want_hash="$(tauri_source_hash)"

  local cur_hash=""
  [[ -f "$stamp_file" ]] && cur_hash="$(cat "$stamp_file")"

  if [[ -x "$bin_path" && "$cur_hash" == "$want_hash" ]]; then
    if ! $DRY_RUN; then
      mkdir -p "${BIN_DIR}"
      ln -sfn "$bin_path" "$link_path"
      ln -sfn "$link_path" "$alias_path"
    fi
    log_ok "Tauri 2 Desktop Companion binary up to date (${want_hash:0:12})"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would build Tauri 2 Desktop Companion binary (npx tauri build --no-bundle) and symlink ${alias_path}"
    return 0
  fi

  [[ -d "${HOME}/.cargo/bin" ]] && export PATH="${HOME}/.cargo/bin:${PATH}"
  if ! command -v cargo >/dev/null 2>&1; then
    echo "[ERR] Rust/Cargo not found on PATH; cannot build Tauri 2 Desktop Companion binary." >&2
    return 1
  fi

  log_act "Building Pacteus Tauri 2 native desktop binary (this may take a few minutes on first build)..."
  (cd "$desktop_dir" && npx tauri build --no-bundle)
  if [[ ! -x "$bin_path" ]]; then
    echo "[ERR] Expected Tauri 2 binary missing after build: ${bin_path}" >&2
    return 1
  fi
  printf '%s' "$want_hash" > "$stamp_file"
  mkdir -p "${BIN_DIR}"
  ln -sfn "$bin_path" "$link_path"
  ln -sfn "$link_path" "$alias_path"
  log_ok "Pacteus native desktop binary built and linked at ${alias_path}"
}

# ------------------------------------------------------------------------------
# 4. ActivityWatch (Idempotent User-Space Install)
# ------------------------------------------------------------------------------
find_activitywatch_bin() {
  local aw_dir="${INSTALL_ROOT}/activitywatch"
  local cand
  for cand in \
    "${aw_dir}/aw-tauri/aw-tauri.AppImage" \
    "${aw_dir}/aw-qt" \
    "${BIN_DIR}/activitywatch" \
    "${BIN_DIR}/aw-tauri" \
    "${BIN_DIR}/aw-qt"; do
    if [[ -f "$cand" ]]; then
      echo "$cand"
      return 0
    fi
  done
  if command -v aw-tauri >/dev/null 2>&1; then
    command -v aw-tauri
    return 0
  fi
  if command -v aw-qt >/dev/null 2>&1; then
    command -v aw-qt
    return 0
  fi
  return 1
}

link_activitywatch_bins() {
  local target_bin="$1"
  local aw_dir="${INSTALL_ROOT}/activitywatch"
  mkdir -p "${BIN_DIR}"
  for rel_exe in \
    aw-tauri/aw-tauri.AppImage \
    aw-qt \
    aw-server/aw-server \
    aw-server \
    aw-server-rust/aw-sync \
    aw-notify/aw-notify \
    aw-watcher-afk/aw-watcher-afk \
    aw-watcher-input/aw-watcher-input \
    aw-watcher-window/aw-watcher-window; do
    [[ -f "${aw_dir}/${rel_exe}" ]] && chmod +x "${aw_dir}/${rel_exe}" 2>/dev/null || true
  done
  ln -sfn "$target_bin" "${BIN_DIR}/activitywatch"
  if [[ "$(basename "$target_bin")" == "aw-tauri.AppImage" ]]; then
    ln -sfn "$target_bin" "${BIN_DIR}/aw-tauri"
  elif [[ "$(basename "$target_bin")" == "aw-qt" ]]; then
    ln -sfn "$target_bin" "${BIN_DIR}/aw-qt"
  fi
  if [[ -f "${aw_dir}/aw-server/aw-server" ]]; then
    chmod +x "${aw_dir}/aw-server/aw-server" 2>/dev/null || true
    ln -sfn "${aw_dir}/aw-server/aw-server" "${BIN_DIR}/aw-server"
  elif [[ -f "${aw_dir}/aw-server" ]]; then
    chmod +x "${aw_dir}/aw-server" 2>/dev/null || true
    ln -sfn "${aw_dir}/aw-server" "${BIN_DIR}/aw-server"
  fi
}

install_activitywatch() {
  local aw_dir="${INSTALL_ROOT}/activitywatch"
  local existing_aw=""
  existing_aw="$(find_activitywatch_bin || true)"
  if [[ -n "$existing_aw" ]]; then
    if ! $DRY_RUN; then
      link_activitywatch_bins "$existing_aw"
    fi
    log_ok "ActivityWatch already installed (${existing_aw})"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would download latest ActivityWatch Linux x86_64 release into ${aw_dir} and symlink into ${BIN_DIR}"
    return 0
  fi

  log_act "Downloading ActivityWatch Linux release..."
  local dl_url=""
  dl_url="$(
    curl -fsSL --max-time 15 https://api.github.com/repos/ActivityWatch/activitywatch/releases/latest 2>/dev/null \
      | python3 -c '
import json, sys
data = json.load(sys.stdin)
for a in data.get("assets", []):
    n = a.get("name", "").lower()
    if "linux" in n and "x86_64" in n and n.endswith(".zip"):
        print(a["browser_download_url"])
        break
' || true
  )"

  if [[ -z "$dl_url" ]]; then
    dl_url="https://github.com/ActivityWatch/activitywatch/releases/download/v0.13.2/activitywatch-v0.13.2-linux-x86_64.zip"
  fi

  local tmp_dir
  tmp_dir="$(mktemp -d)"

  curl -fsSL --retry 2 -o "${tmp_dir}/aw.zip" "$dl_url"
  if command -v unzip >/dev/null 2>&1; then
    unzip -q -o "${tmp_dir}/aw.zip" -d "${tmp_dir}/extracted"
  else
    python3 -c '
import os, sys, zipfile
zip_path, dest = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(zip_path) as zf:
    for info in zf.infolist():
        out = zf.extract(info, dest)
        mode = (info.external_attr >> 16) & 0o777
        if mode and os.path.isfile(out):
            os.chmod(out, mode)
' "${tmp_dir}/aw.zip" "${tmp_dir}/extracted"
  fi

  mkdir -p "${INSTALL_ROOT}" "${BIN_DIR}"
  local extracted_root="${tmp_dir}/extracted/activitywatch"
  [[ -d "$extracted_root" ]] || extracted_root="${tmp_dir}/extracted"

  rm -rf "${aw_dir}.new"
  mv "$extracted_root" "${aw_dir}.new"
  rm -rf "${aw_dir}"
  mv "${aw_dir}.new" "${aw_dir}"
  rm -rf "$tmp_dir"

  for rel_exe in \
    aw-tauri/aw-tauri.AppImage \
    aw-qt \
    aw-server/aw-server \
    aw-server \
    aw-server-rust/aw-sync \
    aw-notify/aw-notify \
    aw-watcher-afk/aw-watcher-afk \
    aw-watcher-input/aw-watcher-input \
    aw-watcher-window/aw-watcher-window; do
    [[ -f "${aw_dir}/${rel_exe}" ]] && chmod +x "${aw_dir}/${rel_exe}" 2>/dev/null || true
  done

  local installed_aw=""
  installed_aw="$(find_activitywatch_bin || true)"
  if [[ -n "$installed_aw" ]]; then
    link_activitywatch_bins "$installed_aw"
  fi
  log_ok "ActivityWatch installed into ${aw_dir} (symlinked in ${BIN_DIR})"
}

# ------------------------------------------------------------------------------
# 5. Screenpipe (Idempotent User-Space Install; runs at login, but Pacteus only reads it once you grant the permission)
# ------------------------------------------------------------------------------
install_screenpipe() {
  local sp_dir="${INSTALL_ROOT}/screenpipe"
  local sp_npm_dir="${INSTALL_ROOT}/screenpipe-npm"
  local sp_bin="${BIN_DIR}/screenpipe"

  if command -v screenpipe >/dev/null 2>&1; then
    log_ok "Screenpipe already installed ($(command -v screenpipe))"
    return 0
  fi
  if [[ -x "$sp_bin" ]]; then
    log_ok "Screenpipe already installed (${sp_bin})"
    return 0
  fi
  if [[ -x "${sp_dir}/screenpipe" ]]; then
    if ! $DRY_RUN; then
      mkdir -p "${BIN_DIR}"
      ln -sfn "${sp_dir}/screenpipe" "$sp_bin"
    fi
    log_ok "Screenpipe already installed (${sp_dir}/screenpipe)"
    return 0
  fi
  local existing_npm_bin=""
  existing_npm_bin="$(find "${sp_npm_dir}/node_modules/@screenpipe" -type f -path "*/bin/screenpipe" 2>/dev/null | head -n 1 || true)"
  if [[ -n "$existing_npm_bin" && -x "$existing_npm_bin" ]]; then
    if ! $DRY_RUN; then
      mkdir -p "${BIN_DIR}"
      ln -sfn "$existing_npm_bin" "$sp_bin"
    fi
    log_ok "Screenpipe already installed (${existing_npm_bin})"
    return 0
  fi

  if $DRY_RUN; then
    log_plan "Would install Screenpipe CLI into ${sp_npm_dir} and symlink ${sp_bin} (Pacteus reads it only after 'observe_screen_context' is granted)"
    return 0
  fi

  log_act "Installing Screenpipe CLI into ${BIN_DIR}..."
  mkdir -p "${INSTALL_ROOT}" "${BIN_DIR}"

  # Primary path: official npm package (fast CDN, bundles native binary + tesseract + tessdata)
  if command -v npm >/dev/null 2>&1; then
    mkdir -p "$sp_npm_dir"
    if npm install --prefix "$sp_npm_dir" --no-audit --no-fund screenpipe >/dev/null; then
      local native_bin=""
      native_bin="$(find "${sp_npm_dir}/node_modules/@screenpipe" -type f -path "*/bin/screenpipe" 2>/dev/null | head -n 1 || true)"
      if [[ -n "$native_bin" ]]; then
        chmod +x "$native_bin"
        ln -sfn "$native_bin" "$sp_bin"
        log_ok "Screenpipe installed and linked at ${sp_bin}"
        return 0
      elif [[ -x "${sp_npm_dir}/node_modules/.bin/screenpipe" ]]; then
        ln -sfn "${sp_npm_dir}/node_modules/.bin/screenpipe" "$sp_bin"
        log_ok "Screenpipe installed and linked at ${sp_bin}"
        return 0
      fi
    fi
    log_warn "npm Screenpipe install failed; trying GitHub release tarball..."
  fi

  # Fallback path: direct GitHub release tarball (cli-latest)
  local arch
  arch="$(uname -m)"
  local dl_url=""
  dl_url="$(
    curl -fsSL --max-time 20 https://api.github.com/repos/screenpipe/screenpipe/releases/tags/cli-latest 2>/dev/null \
      | python3 -c '
import json, sys
arch = sys.argv[1].lower()
aliases = ("x86_64", "amd64") if arch in ("x86_64", "amd64") else ("aarch64", "arm64")
data = json.load(sys.stdin)
for a in data.get("assets", []):
    n = a.get("name", "").lower()
    if "linux" in n and any(k in n for k in aliases) and (n.endswith(".tar.gz") or n.endswith(".tgz")):
        print(a["browser_download_url"])
        break
' "$arch" || true
  )"

  if [[ -z "$dl_url" && ( "$arch" == "x86_64" || "$arch" == "amd64" ) ]]; then
    dl_url="https://github.com/screenpipe/screenpipe/releases/download/cli-latest/screenpipe-0.4.60-x86_64-unknown-linux-gnu.tar.gz"
  fi

  if [[ -n "$dl_url" ]]; then
    local tmp_dir
    tmp_dir="$(mktemp -d)"
    if curl -fsSL --retry 2 --connect-timeout 20 --speed-time 45 --speed-limit 1024 --max-time 900 -o "${tmp_dir}/screenpipe.tar.gz" "$dl_url" \
       && mkdir -p "${tmp_dir}/extracted" \
       && tar -xzf "${tmp_dir}/screenpipe.tar.gz" -C "${tmp_dir}/extracted"; then
      local found_bin
      found_bin="$(find "${tmp_dir}/extracted" -type f -name "screenpipe" | head -n 1 || true)"
      if [[ -n "$found_bin" ]]; then
        local bin_parent
        bin_parent="$(dirname "$found_bin")"
        rm -rf "${sp_dir}.new"
        mv "$bin_parent" "${sp_dir}.new"
        rm -rf "${sp_dir}"
        mv "${sp_dir}.new" "${sp_dir}"
        chmod +x "${sp_dir}/screenpipe"
        ln -sfn "${sp_dir}/screenpipe" "$sp_bin"
        rm -rf "$tmp_dir"
        log_ok "Screenpipe installed into ${sp_dir} (symlinked at ${sp_bin})"
        return 0
      fi
    fi
    rm -rf "$tmp_dir"
  fi

  echo "[ERR] Failed to install Screenpipe automatically from npm or GitHub releases." >&2
  return 1
}

# ------------------------------------------------------------------------------
# 6. Idempotent Systemd User Units & XDG Autostart Entries
# ------------------------------------------------------------------------------
install_services() {
  ensure_dir "${SYSTEMD_DIR}"
  ensure_dir "${AUTOSTART_DIR}"
  ensure_dir "${APPLICATIONS_DIR}"

  local aw_exec="${BIN_DIR}/activitywatch"
  if [[ ! -x "$aw_exec" ]]; then
    aw_exec="$(find_activitywatch_bin || echo "${BIN_DIR}/activitywatch")"
  fi
  local sp_exec="${BIN_DIR}/screenpipe"
  command -v screenpipe >/dev/null 2>&1 && sp_exec="$(command -v screenpipe)"

  local sp_args="record --port 3030"
  if [[ -x "$sp_exec" ]]; then
    local sp_help=""
    if sp_help="$("$sp_exec" --help 2>&1)"; then
      if ! grep -qw "record" <<< "$sp_help"; then
        sp_args="--port 3030"
      fi
    fi
    # Pacteus only reads the screen (OCR text + window names). Switch off what it does not use, but only flags this
    # Screenpipe version really has (its options change between releases). Audio capture + transcription is by far the
    # biggest cost (a speech model running all day), so it goes first.
    local rec_help="$sp_help"
    if [[ "$sp_args" == record* ]]; then
      rec_help="$("$sp_exec" record --help 2>&1 || true)"
    fi
    local slim_flag
    for slim_flag in --disable-audio --disable-telemetry; do
      if grep -q -- "$slim_flag" <<< "$rec_help"; then
        sp_args="${sp_args} ${slim_flag}"
      fi
    done
    # Anything extra you want, e.g. PACTEUS_SCREENPIPE_EXTRA_ARGS="--fps 0.5 --ignored-windows Bitwarden"
    [[ -n "${PACTEUS_SCREENPIPE_EXTRA_ARGS:-}" ]] && sp_args="${sp_args} ${PACTEUS_SCREENPIPE_EXTRA_ARGS}"
  fi

  local companion_exec="sh -c \"cd ${REPO_ROOT}/apps/desktop && npm run tauri dev\""
  if [[ -x "${BIN_DIR}/pacteus" ]]; then
    companion_exec="${BIN_DIR}/pacteus"
  elif [[ -x "${BIN_DIR}/pacteus-companion" ]] || ( $BUILD_TAURI && ! $SKIP_NODE ); then
    companion_exec="${BIN_DIR}/pacteus-companion"
  fi

  local icon_src="${REPO_ROOT}/apps/desktop/src-tauri/icons/128x128@2x.png"
  if [[ ! -f "$icon_src" ]]; then
    icon_src="${REPO_ROOT}/apps/desktop/src-tauri/icons/128x128.png"
  fi
  local icon_dest="${INSTALL_ROOT}/icons/pacteus.png"
  local hicolor_icon="${HOME}/.local/share/icons/hicolor/256x256/apps/pacteus.png"
  if [[ -f "$icon_src" ]]; then
    if [[ -f "$icon_dest" ]] && cmp -s "$icon_src" "$icon_dest"; then
      :
    elif $DRY_RUN; then
      log_plan "Would install desktop icon: ${icon_dest}"
    else
      mkdir -p "${INSTALL_ROOT}/icons"
      cp "$icon_src" "$icon_dest"
    fi
    if [[ "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]]; then
      if [[ -f "$hicolor_icon" ]] && cmp -s "$icon_src" "$hicolor_icon"; then
        :
      elif $DRY_RUN; then
        log_plan "Would install hicolor icon: ${hicolor_icon}"
      else
        mkdir -p "${HOME}/.local/share/icons/hicolor/256x256/apps"
        cp "$icon_src" "$hicolor_icon"
        if command -v gtk-update-icon-cache >/dev/null 2>&1; then
          gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" >/dev/null 2>&1 || true
        fi
      fi
    fi
  fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-backend.service" <<EOF
[Unit]
Description=Pacteus Local-First Background Runtime
After=network-online.target postgresql.service

[Service]
Type=simple
WorkingDirectory=${REPO_ROOT}/backend
ExecStart=${REPO_ROOT}/backend/.venv/bin/uvicorn app.main:app --host \${PACTEUS_BIND_HOST} --port 18420
Restart=on-failure
RestartSec=5
TimeoutStopSec=5
# 127.0.0.1 = this machine only. Set PACTEUS_BIND_HOST=0.0.0.0 in ~/.config/pacteus/server.env to let a phone on
# your LAN/Tailscale connect (the API token is then mandatory, and use HTTPS if it leaves a trusted network).
Environment=PACTEUS_BIND_HOST=127.0.0.1
Environment=PACTEUS_WEB_DIR=${REPO_ROOT}/apps/web/dist
Environment=PACTEUS_ENABLE_BACKGROUND_LOOPS=true
Environment=PACTEUS_DATABASE_URL=postgresql+psycopg://personal_os:personal_os_dev@127.0.0.1:5432/personal_os
# Collectors are pushed by the desktop app (collector agent). Put PACTEUS_API_TOKEN and any overrides
# (PACTEUS_LLM_BASE_URL, PACTEUS_ENABLE_LOCAL_COLLECTORS=true, ...) in ~/.config/pacteus/server.env.
EnvironmentFile=-%h/.config/pacteus/server.env

[Install]
WantedBy=default.target
EOF
  then SYSTEMD_CHANGED=true; fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-desktop.service" <<EOF
[Unit]
Description=Pacteus Floating Companion & Desktop App
PartOf=graphical-session.target
After=graphical-session.target pacteus-backend.service
Wants=pacteus-backend.service

[Service]
Type=simple
Environment=WEBKIT_DISABLE_DMABUF_RENDERER=1
ExecStart=${companion_exec}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
EOF
  then SYSTEMD_CHANGED=true; fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-temporal-worker.service" <<EOF
[Unit]
Description=Pacteus Temporal Durable Workflow Worker
After=network-online.target pacteus-backend.service

[Service]
Type=simple
WorkingDirectory=${REPO_ROOT}/backend
ExecStart=${REPO_ROOT}/backend/.venv/bin/python -m app.jobs.temporal_worker
Restart=on-failure
RestartSec=5
Environment=PACTEUS_TEMPORAL_ADDRESS=localhost:7233

[Install]
WantedBy=default.target
EOF
  then SYSTEMD_CHANGED=true; fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-activitywatch.service" <<EOF
[Unit]
Description=Pacteus ActivityWatch Collector (:5600)
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
Environment=APPIMAGE_EXTRACT_AND_RUN=1
ExecStart=${aw_exec}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=graphical-session.target
EOF
  then SYSTEMD_CHANGED=true; fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-aw-watcher.service" <<EOF
[Unit]
Description=Pacteus Wayland/X11 ActivityWatch Watcher
PartOf=graphical-session.target
After=graphical-session.target pacteus-activitywatch.service

[Service]
Type=simple
WorkingDirectory=${REPO_ROOT}/backend
ExecStart=${REPO_ROOT}/backend/.venv/bin/python -m app.integrations.activitywatch.watcher
Restart=always
RestartSec=5

[Install]
WantedBy=graphical-session.target
EOF
  then SYSTEMD_CHANGED=true; fi

  if write_if_changed "${SYSTEMD_DIR}/pacteus-screenpipe.service" <<EOF
[Unit]
Description=Pacteus Screenpipe Screen Collector (:3030, screen only; Pacteus uses it only with your permission)
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart=${sp_exec} ${sp_args}
Restart=always
RestartSec=10
# Keep the recorder small: it is a background collector, not a foreground app.
Nice=10

[Install]
WantedBy=graphical-session.target
EOF
  then SYSTEMD_CHANGED=true; fi

  local ext_src="${REPO_ROOT}/infrastructure/gnome-extension/pacteus-window-tracker@pacteus.local"
  if command -v gnome-shell >/dev/null 2>&1 && [[ -d "$ext_src" && "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]]; then
    local ext_dest="${PACTEUS_GNOME_EXT_DIR:-${PERSONAL_OS_GNOME_EXT_DIR:-${HOME}/.local/share/gnome-shell/extensions}}/pacteus-window-tracker@pacteus.local"
    local ext_changed=false
    for fname in metadata.json extension.js; do
      if [[ ! -f "${ext_dest}/${fname}" ]] || ! cmp -s "${ext_src}/${fname}" "${ext_dest}/${fname}"; then
        ext_changed=true
      fi
    done
    if $ext_changed; then
      if $DRY_RUN; then
        log_plan "Would install GNOME Shell window-tracker extension to ${ext_dest}"
      else
        mkdir -p "$ext_dest"
        cp "${ext_src}/metadata.json" "${ext_dest}/metadata.json"
        cp "${ext_src}/extension.js" "${ext_dest}/extension.js"
        log_act "Updated GNOME Shell extension: ${ext_dest}"
        if command -v gnome-extensions >/dev/null 2>&1; then
          local ext_zip
          ext_zip="$(mktemp /tmp/pacteus-ext-XXXXXX.zip)"
          if command -v python3 >/dev/null 2>&1 && (cd "$ext_src" && python3 -m zipfile -c "$ext_zip" metadata.json extension.js >/dev/null 2>&1); then
            gnome-extensions install --force "$ext_zip" >/dev/null 2>&1 || true
          fi
          rm -f "$ext_zip"
          gnome-extensions disable personal-os-window-tracker@personal-os.local >/dev/null 2>&1 || true
          gnome-extensions enable pacteus-window-tracker@pacteus.local >/dev/null 2>&1 || true
        fi
      fi
    else
      log_ok "Unchanged GNOME Shell extension: ${ext_dest}"
    fi
  fi

  # Auto-launch on login is handled by pacteus-desktop.service; keep XDG autostart disabled to avoid duplicate instances.
  write_if_changed "${AUTOSTART_DIR}/pacteus-companion.desktop" <<EOF || true
[Desktop Entry]
Type=Application
Name=Pacteus Companion
Comment=Local-first Tauri 2 always-on floating chat (managed by pacteus-desktop.service)
Exec=${companion_exec}
Icon=${icon_dest}
Terminal=false
X-GNOME-Autostart-enabled=false
Categories=Utility;
EOF

  write_if_changed "${APPLICATIONS_DIR}/pacteus.desktop" <<EOF || true
[Desktop Entry]
Type=Application
Name=Pacteus
Comment=Local-first AI personal companion and life-management desktop app
Exec=${companion_exec} --open-app
Icon=${icon_dest}
Terminal=false
Categories=Utility;Office;
StartupNotify=true
StartupWMClass=pacteus-desktop
EOF

  if $SYSTEMD_CHANGED && ! $DRY_RUN && [[ "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]]; then
    if systemctl --user daemon-reload >/dev/null 2>&1; then
      log_act "Reloaded systemd --user daemon"
      if systemctl --user is-active --quiet pacteus-backend 2>/dev/null; then
        systemctl --user restart pacteus-backend >/dev/null 2>&1 || true
        log_act "Restarted pacteus-backend service on port 18420"
      fi
      # A changed Screenpipe command line only takes effect after a restart (this also re-asks GNOME for screen sharing).
      if systemctl --user is-active --quiet pacteus-screenpipe 2>/dev/null; then
        systemctl --user restart pacteus-screenpipe >/dev/null 2>&1 || true
        log_act "Restarted pacteus-screenpipe with the new options"
      fi
    else
      log_ok "systemd --user bus inactive in current shell; run 'systemctl --user daemon-reload' in a login session"
    fi
  fi
  enable_startup
}

# Start everything automatically. systemd user services start when you log in (the desktop app, ActivityWatch and
# Screenpipe need your graphical session, so they cannot run before that). With "linger" the backend also starts at
# boot, so a phone can reach the server before anyone has logged in.
enable_startup() {
  [[ "${SYSTEMD_DIR}" == "${HOME}/.config/systemd/user" ]] || return 0
  local units=(pacteus-backend pacteus-desktop)
  if ! $SKIP_COLLECTORS; then
    units+=(pacteus-activitywatch pacteus-aw-watcher pacteus-screenpipe)
  fi
  if ! $STARTUP; then
    log_ok "Startup: leaving services disabled (--no-startup). Enable later with: systemctl --user enable --now ${units[*]}"
    return 0
  fi
  if $DRY_RUN; then
    log_plan "Would enable at login and start now: ${units[*]}"
    $LINGER && log_plan "Would run: loginctl enable-linger ${USER:-$(id -un)} (backend starts at boot)"
    return 0
  fi
  if ! systemctl --user show-environment >/dev/null 2>&1; then
    log_warn "systemd --user is not reachable from this shell. In a normal login session run: systemctl --user enable --now ${units[*]}"
    return 0
  fi
  local u
  for u in "${units[@]}"; do
    if [[ ! -f "${SYSTEMD_DIR}/${u}.service" ]]; then
      continue
    fi
    if ! systemctl --user is-enabled --quiet "$u" 2>/dev/null; then
      if systemctl --user enable "$u" >/dev/null 2>&1; then
        log_act "Enabled at login: $u"
      else
        log_warn "Could not enable $u"
      fi
    else
      log_ok "Already enabled at login: $u"
    fi
    # Start what is not running yet (the desktop app needs a graphical session; skip it quietly otherwise).
    if ! systemctl --user is-active --quiet "$u" 2>/dev/null; then
      if [[ "$u" == pacteus-desktop || "$u" == pacteus-activitywatch || "$u" == pacteus-aw-watcher || "$u" == pacteus-screenpipe ]] \
         && [[ -z "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]]; then
        log_info "No graphical session in this shell: $u will start at your next login"
        continue
      fi
      systemctl --user start "$u" >/dev/null 2>&1 && log_act "Started: $u" || log_warn "$u did not start (see: journalctl --user -u $u -n 30)"
    fi
  done
  if $LINGER; then
    local me="${USER:-$(id -un)}"
    if [[ "$(loginctl show-user "$me" -p Linger --value 2>/dev/null)" == "yes" ]]; then
      log_ok "Linger already on: the backend starts at boot"
    elif loginctl enable-linger "$me" >/dev/null 2>&1; then
      log_act "Enabled linger: the backend now starts at boot, before login"
    else
      log_warn "Could not enable linger (run: sudo loginctl enable-linger $me). The backend will start when you log in instead."
    fi
  fi
  log_info "Desktop app, ActivityWatch and Screenpipe start when you log in. For them to start right at boot, turn on automatic login (GNOME Settings > System > Users)."
}

# ------------------------------------------------------------------------------
# 7. Server/client connection config (API token shared by backend + desktop app)
# ------------------------------------------------------------------------------
ensure_server_config() {
  local cfg_dir="${PACTEUS_CONFIG_DIR:-${XDG_CONFIG_HOME:-${HOME}/.config}/pacteus}"
  local env_file="${cfg_dir}/server.env"
  local json_file="${cfg_dir}/server.json"

  if [[ -f "$env_file" ]] && grep -q '^PACTEUS_API_TOKEN=.' "$env_file"; then
    log_ok "API token already configured (${env_file})"
  elif $DRY_RUN; then
    log_plan "Would create ${env_file} with a generated PACTEUS_API_TOKEN (mode 600)"
  else
    log_act "Creating ${env_file} with a generated API token"
    mkdir -p "$cfg_dir"
    local token
    token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    ( umask 077
      {
        [[ -f "$env_file" ]] && grep -v '^PACTEUS_API_TOKEN=' "$env_file"
        echo "PACTEUS_API_TOKEN=${token}"
      } > "${env_file}.tmp" && mv "${env_file}.tmp" "$env_file" )
    chmod 600 "$env_file"
    SYSTEMD_CHANGED=true
  fi

  # The desktop app reads the same token so it can talk to this server out of the box.
  if [[ -f "$json_file" ]]; then
    log_ok "Desktop connection config exists (${json_file})"
  elif $DRY_RUN; then
    log_plan "Would create ${json_file} pointing the desktop app at http://127.0.0.1:18420"
  elif [[ -f "$env_file" ]]; then
    local t
    t="$(grep '^PACTEUS_API_TOKEN=' "$env_file" | head -1 | cut -d= -f2-)"
    ( umask 077
      printf '{\n  "api_base": "http://127.0.0.1:18420",\n  "token": "%s"\n}\n' "$t" > "$json_file" )
    chmod 600 "$json_file"
    log_act "Wrote ${json_file}"
  fi
}

main() {
  echo "=== Pacteus Idempotent Installer ==="
  ensure_server_config
  install_backend
  if ! $SKIP_NODE; then
    # One npm workspace at the repo root covers apps/web (Expo web), apps/mobile, apps/desktop and packages/*.
    install_node_app "Pacteus JS workspace (web, mobile, desktop)" "${REPO_ROOT}"
  else
    log_ok "Skipping Node apps (--skip-node)"
  fi
  ensure_rust
  ensure_system_deps
  build_tauri_companion
  if ! $SKIP_COLLECTORS; then
    install_activitywatch
    install_screenpipe
  else
    log_ok "Skipping collectors (--skip-collectors)"
  fi
  install_services
  if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
    log_info "Add ${BIN_DIR} to PATH to run installed binaries directly: export PATH=\"${BIN_DIR}:\$PATH\""
  fi
  if [[ -d "${HOME}/.cargo/bin" && ":${PATH}:" != *":${HOME}/.cargo/bin:"* ]]; then
    log_info "Add Cargo to your shell PATH: export PATH=\"${HOME}/.cargo/bin:\$PATH\""
  fi
  log_info "Voice: pick the speech-to-text and text-to-speech engines in Settings > Voice (download the local models there). On Wayland, bind the hotkey with: bash tools/bind-voice-hotkey.sh"
  echo "=== Done ==="
}

main
