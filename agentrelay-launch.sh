#!/usr/bin/env bash
set -euo pipefail

release=$(readlink -f -- "$1")
config=$2
if [[ -x "$release/agentrelay" ]]; then
    exec "$release/agentrelay" --config "$config"
fi
# Compatibility for releases staged before the Go migration.
exec "$release/venv/bin/python" "$release/agentrelay_mcp.py" --config "$config"
