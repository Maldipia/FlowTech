#!/bin/bash
# Double-click to open the TYG Flow dashboard. Close this window to stop it.
cd "$(dirname "$0")" || exit 1
if [ ! -d .venv ]; then
  echo "First-time setup: creating the Python environment (needs uv: brew install uv)…"
  uv venv --python 3.12 && uv pip install -r requirements.txt || { echo "Setup failed."; read -r; exit 1; }
fi
source .venv/bin/activate
python -m tygflow ui
