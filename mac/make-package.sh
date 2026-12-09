#!/bin/bash
# Make a zip of gRill for another Mac: code only (app, page scripts, Local RAG pipeline code,
# wiki-builder skill, installer). Never vault notes, indexes, models, venvs, logs, tokens or settings.
#   ./make-package.sh [destination folder]     (default: ~/Desktop)
# The same as Settings > This app > Copy app to another Mac.
cd "$(dirname "$0")" || exit 1
DEST="${1:-$HOME/Desktop}"
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
exec "$PY" - "$DEST" <<'EOF'
import sys
sys.path.insert(0, "app")
import package
r = package.export_package(sys.argv[1])
print(r["message"])
print(r["path"])
EOF
