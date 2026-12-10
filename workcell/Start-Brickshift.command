#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  "${BRICKSHIFT_PYTHON:-python3}" -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/fetch_assets.py
exec .venv/bin/python -m sim.server --open "$@"
