#!/usr/bin/env bash
set -euo pipefail
umask 077
BASE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
STATE="$HOME/.local/state/wsl-dev-harness"
mkdir -p "$STATE"
if systemctl --user is-active --quiet wsl-dev-harness.service 2>/dev/null; then
  echo 'systemd MCP service is already running; refusing duplicate start.' >&2; exit 1
fi
if [[ -f "$STATE/server.pid" ]] && kill -0 "$(cat "$STATE/server.pid")" 2>/dev/null; then
  echo 'Existing PID is live; refusing duplicate start.' >&2; exit 1
fi
# No API key or inherited credentials passed to MCP service.
nohup env -i HOME="$HOME" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 \
  "$BASE/.venv/bin/python" "$BASE/server.py" > "$STATE/server.log" 2>&1 < /dev/null &
echo "$!" > "$STATE/server.pid"
for _ in {1..15}; do
  if "$BASE/.venv/bin/python" "$BASE/probe.py"; then exit 0; fi
  if ! kill -0 "$(cat "$STATE/server.pid")" 2>/dev/null; then break; fi
  sleep 1
done
echo "MCP startup failed; final diagnostic:" >&2
"$BASE/.venv/bin/python" "$BASE/probe.py" --verbose >&2 || true
tail -n 35 "$STATE/server.log" >&2
exit 1
