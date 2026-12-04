#!/usr/bin/env bash
# Local development: set up the environment and start the site at http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  if command -v uv >/dev/null 2>&1; then uv venv .venv --python 3.12; else python3 -m venv .venv; fi
fi
if command -v uv >/dev/null 2>&1; then
  uv pip install -q --python .venv/bin/python -r requirements-dev.txt
else
  .venv/bin/pip install -q -r requirements-dev.txt
fi
.venv/bin/python scripts/fetch_pyodide.py
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8000}"
