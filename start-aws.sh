#!/bin/bash
# Use the Mac worker's dedicated data stack. Never share its queue with EC2.
set -eu
cd "$(dirname "$0")"
umask 077
for user in A B; do
    read -r -s -p "Choose a temporary dashboard password for demo user $user: " password
    echo
    if [ "${#password}" -lt 12 ]; then
        echo "Use at least 12 characters."
        exit 1
    fi
    export "LIVE_PASSWORD_$user=$password"
done
unset password
.venv/bin/python -c "import live; live.configure(); import forecast; forecast.setup()"
.venv/bin/python live.py worker &
worker=$!
trap 'kill "$worker" 2>/dev/null || true' EXIT
.venv/bin/python live.py api
