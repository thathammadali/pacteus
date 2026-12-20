#!/usr/bin/env bash
# Bind a keyboard shortcut to the Pacteus screen assistant on GNOME (X11 and Wayland).
#
# Why: on native Wayland, apps cannot register global hotkeys. Instead the desktop itself runs
# `pacteus --assist-toggle`, which tells the running Pacteus app to open or close the screen assistant.
#
#   bash tools/bind-assist-hotkey.sh                 # Ctrl+Alt+A
#   bash tools/bind-assist-hotkey.sh '<Super>a'      # any GNOME accelerator
#   bash tools/bind-assist-hotkey.sh --remove        # undo
#
# Other desktops (KDE, Sway, Hyprland, XFCE...): bind your own key to the command it prints with --print.
set -euo pipefail

BIN="${PACTEUS_BIN:-$HOME/.local/bin/pacteus}"
CMD="$BIN --assist-toggle"
BINDING="<Control><Alt>a"
ACTION=bind
for a in "$@"; do
  case "$a" in
    --remove) ACTION=remove ;;
    --print) echo "$CMD"; exit 0 ;;
    -h|--help) sed -n 2,12p "$0"; exit 0 ;;
    *) BINDING="$a" ;;
  esac
done

if ! command -v gsettings >/dev/null 2>&1; then
  echo "gsettings not found (not GNOME?). Bind a key in your desktop's keyboard settings to:" >&2
  echo "  $CMD" >&2
  exit 1
fi

SCHEMA=org.gnome.settings-daemon.plugins.media-keys
SLOT=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/pacteus-assist/

# Merge/remove our slot in the list of custom keybindings without touching the others.
current="$(gsettings get "$SCHEMA" custom-keybindings)"
updated="$(python3 - "$current" "$SLOT" "$ACTION" <<'PY'
import ast, sys
cur, slot, action = sys.argv[1].strip(), sys.argv[2], sys.argv[3]
if cur.startswith("@as"):
    cur = cur[3:].strip()
items = list(ast.literal_eval(cur))
if action == "bind" and slot not in items:
    items.append(slot)
if action == "remove":
    items = [i for i in items if i != slot]
print(repr(items))
PY
)"

if [[ "$ACTION" == remove ]]; then
  gsettings set "$SCHEMA" custom-keybindings "$updated"
  gsettings reset "$SCHEMA.custom-keybinding:$SLOT" name 2>/dev/null || true
  gsettings reset "$SCHEMA.custom-keybinding:$SLOT" command 2>/dev/null || true
  gsettings reset "$SCHEMA.custom-keybinding:$SLOT" binding 2>/dev/null || true
  echo "Removed the Pacteus screen assistant shortcut."
  exit 0
fi

if [[ ! -x "$BIN" ]]; then
  echo "Note: $BIN does not exist yet. Run infrastructure/install.sh first (or set PACTEUS_BIN)." >&2
fi

gsettings set "$SCHEMA" custom-keybindings "$updated"
gsettings set "$SCHEMA.custom-keybinding:$SLOT" name "Pacteus screen assistant"
gsettings set "$SCHEMA.custom-keybinding:$SLOT" command "$CMD"
gsettings set "$SCHEMA.custom-keybinding:$SLOT" binding "$BINDING"
echo "Done: $BINDING now runs: $CMD"
echo "If another shortcut already uses that key, GNOME will pick one of them. Change it in Settings > Keyboard > Shortcuts."
