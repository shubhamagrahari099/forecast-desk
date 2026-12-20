#!/bin/sh
set -eu
cd "$(dirname "$0")"
.venv/bin/python -c "import forecast; forecast.setup()"
.venv/bin/python forecast.py &
worker=$!
trap 'kill "$worker" 2>/dev/null || true' EXIT
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
