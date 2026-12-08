#!/usr/bin/env bash
set -euo pipefail

release=$(readlink -f -- "$1")
exec "$release/agentrelay" --config "$2"
