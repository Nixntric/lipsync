#!/bin/sh
cd "$(dirname "$(readlink -f "$0")")"
exec .venv/bin/python caerulea.py "$@"
