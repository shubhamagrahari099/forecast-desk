#!/bin/sh
# Run the API and the worker on this machine.
#   ./start.sh          Mac demo (config/local.env): SQLite queue, no AWS calls
#   ./start.sh <name>   any other profile in config/<name>.env
# Secrets such as LLM_API_KEY go in the gitignored .env file, which is read automatically.
set -eu
cd "$(dirname "$0")"
export FORECAST_PROFILE="${1:-local}"
[ -f "config/$FORECAST_PROFILE.env" ] || { echo "No config/$FORECAST_PROFILE.env"; exit 1; }
[ -d .models ] || echo "Note: no .models folder; run deploy/install_models.sh for local models (guided replies otherwise)."
.venv/bin/python forecast.py &
worker=$!
trap 'kill "$worker" 2>/dev/null || true' EXIT
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
