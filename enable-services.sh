#!/usr/bin/env bash
set -euo pipefail
umask 077
# Optional local setup. Credentials remain in a mode-600 local file.
systemctl --user show-environment >/dev/null
STATE="$HOME/.local/state/wsl-dev-harness"
BASE="$HOME/.local/share/wsl-dev-harness"
CONF="$HOME/.config/wsl-dev-harness"
[[ -x "$BASE/.venv/bin/python" && -x "$HOME/.local/bin/tunnel-client" && -f "$CONF/config.json" ]]
if [[ -f "$STATE/server.pid" ]] && kill -0 "$(cat "$STATE/server.pid")" 2>/dev/null; then
  echo 'Stop the old manual MCP server after all jobs finish.' >&2; exit 1
fi
if pgrep -u "$(id -u)" -x tunnel-client >/dev/null; then
  echo 'Stop the old foreground tunnel first (Ctrl+C). No process was killed.' >&2; exit 1
fi
mkdir -p "$CONF" "$HOME/.config/systemd/user" "$HOME/.local/share/openai-tunnel"
KEYFILE="$CONF/tunnel.env"
if [[ -e "$KEYFILE" ]]; then
  echo 'Existing tunnel credentials retained.'
else
  read -r -p 'Tunnel ID: ' TUNNEL </dev/tty
  read -r -s -p 'Runtime API key: ' KEY </dev/tty; printf '\n'
  [[ "$TUNNEL" =~ ^[A-Za-z0-9_-]+$ && "$KEY" =~ ^[A-Za-z0-9_-]+$ ]] || { echo 'Invalid key format'; exit 1; }
  (set -o noclobber; printf 'CONTROL_PLANE_TUNNEL_ID=%s\nCONTROL_PLANE_API_KEY=%s\n' "$TUNNEL" "$KEY" > "$KEYFILE")
  unset KEY TUNNEL
fi
[[ -f "$KEYFILE" && ! -L "$KEYFILE" ]]
chmod 600 "$KEYFILE"
cat > "$HOME/.config/systemd/user/wsl-dev-harness.service" <<'UNIT'
[Unit]
Description=WSL Development MCP server
[Service]
Type=simple
ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 %h/.local/share/wsl-dev-harness/.venv/bin/python %h/.local/share/wsl-dev-harness/server.py
Restart=always
RestartSec=3
UMask=0077
[Install]
WantedBy=default.target
UNIT
cat > "$HOME/.config/systemd/user/wsl-dev-harness-tunnel.service" <<'UNIT'
[Unit]
Description=OpenAI Secure MCP Tunnel
After=wsl-dev-harness.service
Requires=wsl-dev-harness.service
PartOf=wsl-dev-harness.service
[Service]
Type=simple
ExecStartPre=/bin/bash -c 'for i in {1..30}; do %h/.local/share/wsl-dev-harness/.venv/bin/python %h/.local/share/wsl-dev-harness/probe.py && exit 0; sleep 1; done; exit 1'
TimeoutStartSec=210
EnvironmentFile=%h/.config/wsl-dev-harness/tunnel.env
ExecStart=%h/.local/bin/tunnel-client run --mcp-server-url http://127.0.0.1:8769/mcp --health.listen-addr 127.0.0.1:0 --health.url-file %h/.local/share/openai-tunnel/health.url
Restart=always
RestartSec=5
UMask=0077
[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now wsl-dev-harness.service wsl-dev-harness-tunnel.service
systemctl --user is-active wsl-dev-harness.service wsl-dev-harness-tunnel.service
for i in {1..30}; do
  URL=$(cat "$HOME/.local/share/openai-tunnel/health.url" 2>/dev/null || true)
  if [[ "$URL" =~ ^http://127\.0\.0\.1:[0-9]+$ ]] && curl -fsS --max-time 3 "$URL/readyz"; then
    echo
    echo 'Tunnel ready. Windows boot alone is not guaranteed to start WSL.'
    exit 0
  fi
  sleep 1
done
echo 'Tunnel readiness failed; inspect user service journal.' >&2
exit 1
