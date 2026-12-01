#!/usr/bin/env bash
# Caerulea installer: Python venv + app-menu launcher. Safe to re-run.
set -euo pipefail
APP="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$APP"
bold() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

bold "Checking system packages"
need=()
command -v pw-record >/dev/null || need+=(pipewire-bin)
command -v wpctl >/dev/null || need+=(wireplumber)
python3 -c "import tkinter" 2>/dev/null || need+=(python3-tk)
python3 -c "import ensurepip" 2>/dev/null || need+=(python3-venv)
if [ ${#need[@]} -gt 0 ]; then
    echo "Missing: ${need[*]}"
    if command -v apt-get >/dev/null; then
        read -rp "Install them with apt (asks for your password)? [Y/n] " ans
        [[ "${ans:-y}" =~ ^[Yy]$ ]] || exit 1
        pkexec apt-get install -y "${need[@]}"
    else
        echo "Install the equivalents with your package manager, then re-run." >&2; exit 1
    fi
else
    echo "All present."
fi

bold "Python environment"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
echo "OK."

bold "App launcher"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DEST"
sed "s|@APP@|$APP|g" packaging/caerulea.desktop.in > "$DEST/caerulea.desktop"
update-desktop-database "$DEST" >/dev/null 2>&1 || true
echo "Added Caerulea to your app menu (or run ./run.sh)."
