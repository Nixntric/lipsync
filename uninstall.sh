#!/usr/bin/env bash
# Removes the LipSync launcher. Leaves this folder and ~/.config/lipsync.
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/lipsync.desktop"
echo "LipSync launcher removed."
