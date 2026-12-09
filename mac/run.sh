#!/bin/bash
# Start gRill from this folder (uses .venv, created by ./install.sh).
#   ./run.sh            the app window
#   ./run.sh --browser  browser mode on http://127.0.0.1:8770 (for debugging; no folder pickers)
cd "$(dirname "$0")" || exit 1
PY=.venv/bin/python
if [ ! -x "$PY" ]; then
  echo "No .venv yet. Run ./install.sh first (or: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt)." >&2
  exit 1
fi
if [ "$1" = "--browser" ]; then
  shift
  exec "$PY" app/server.py "$@"
fi
exec "$PY" AgentDashboard.py "$@"
