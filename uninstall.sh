#!/usr/bin/env bash
# Removes the Caerulea launcher. Leaves this folder and ~/.config/caerulea.
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/caerulea.desktop"
echo "Caerulea launcher removed."
