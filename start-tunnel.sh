#!/usr/bin/env bash
set -euo pipefail
umask 077
BASE="$HOME/.local/share/openai-tunnel"
read -r -p 'Tunnel ID: ' CONTROL_PLANE_TUNNEL_ID </dev/tty
read -r -s -p 'Runtime API Key: ' CONTROL_PLANE_API_KEY </dev/tty
printf '\n'
export CONTROL_PLANE_TUNNEL_ID CONTROL_PLANE_API_KEY
exec "$HOME/.local/bin/tunnel-client" run \
  --mcp-server-url http://127.0.0.1:8769/mcp \
  --health.listen-addr 127.0.0.1:0 \
  --health.url-file "$BASE/health.url"
