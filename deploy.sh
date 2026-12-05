#!/usr/bin/env bash
set -euo pipefail
umask 077
SRC=$(cd "$(dirname "$0")" && pwd)
DEST="$HOME/.local/share/wsl-dev-harness"
STATE="$HOME/.local/state/wsl-dev-harness"
LEGACY=0
if [[ $# -gt 0 ]]; then
  [[ $# -eq 1 && "$1" == "--legacy-idle-confirmed" ]] || { echo 'Usage: bash deploy.sh [--legacy-idle-confirmed]'; exit 1; }
  LEGACY=1
fi
[[ -x "$DEST/.venv/bin/python" ]]
mkdir -p "$STATE"
exec 9>"$STATE/deploy.lock"
flock -n 9 || { echo 'Another deployment is in progress.' >&2; exit 1; }
"$DEST/.venv/bin/python" - "$LEGACY" <<'PY'
import asyncio,json,sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
async def check():
    async with asyncio.timeout(10):
        async with streamablehttp_client('http://127.0.0.1:8769/mcp') as (r,w,_):
            async with ClientSession(r,w) as s:
                await s.initialize()
                tools={t.name for t in (await s.list_tools()).tools}
                if 'list_jobs' not in tools:
                    if sys.argv[1]!='1': raise SystemExit('Legacy server: manually verify idle jobs then use --legacy-idle-confirmed')
                    print('Legacy idle confirmed by operator')
                    return
                x=await s.call_tool('list_jobs',{'limit':200})
                if x.isError: raise SystemExit('Job list failed')
                data=x.structuredContent or json.loads(x.content[0].text)
                if 'result' in data and isinstance(data['result'],dict): data=data['result']
                if data.get('active_jobs',sum(j['status'] in ('queued','running') for j in data['jobs'])):
                    raise SystemExit('Active jobs: stop deployment')
asyncio.run(check())
PY
# Tests must never import the live configuration or live state.
if ! (
  TEST_ROOT=$(mktemp -d)
  trap 'rm -rf -- "$TEST_ROOT"' EXIT
  mkdir -m 700 "$TEST_ROOT/workspace" "$TEST_ROOT/state"
  export DEV_HARNESS_CONFIG="$TEST_ROOT/config.json" DEV_HARNESS_STATE="$TEST_ROOT/state"
  export DEV_HARNESS_WORKSPACE="$TEST_ROOT/workspace" DEV_HARNESS_PROJECTS=""
  printf '{}\n' > "$DEV_HARNESS_CONFIG"
  cd "$SRC"
  "$DEST/.venv/bin/python" -m unittest -v
); then
  echo 'PREFLIGHT_FAILED: release unit tests failed; live service was not changed' >&2
  exit 1
fi
# Preserve the exact installed release independently of upgrade.sh's backup.
FILES=(server.py probe.py test_server.py configure.py requirements.txt start-server.sh start-tunnel.sh codex_runtime.py gpt_supervisor.py task_finalizer.py codex_controller.py test_codex_runtime.py test_gpt_supervisor.py test_task_finalizer.py test_codex_controller.py codex_launcher.py test_codex_launcher.py dashboard_events.py test_dashboard_events.py dashboard_auth.py dashboard_api.py dashboard_graph.py dashboard_commands.py test_dashboard_api.py test_dashboard_commands.py dashboard_static/index.html dashboard_static/app.css dashboard_static/app.js dashboard_static/api.js dashboard_static/flow.js dashboard_static/inspector.js)
NEW_FILES=(codex_runtime.py gpt_supervisor.py task_finalizer.py codex_controller.py test_codex_runtime.py test_gpt_supervisor.py test_task_finalizer.py test_codex_controller.py codex_launcher.py test_codex_launcher.py dashboard_events.py test_dashboard_events.py dashboard_auth.py dashboard_api.py dashboard_graph.py dashboard_commands.py test_dashboard_api.py test_dashboard_commands.py dashboard_static/index.html dashboard_static/app.css dashboard_static/app.js dashboard_static/api.js dashboard_static/flow.js dashboard_static/inspector.js)
[[ ! -L "$DEST/dashboard_static" ]] || { echo 'Unsafe installed dashboard asset directory'; exit 1; }
BACKUP=$(mktemp -d "$DEST.rollback.XXXXXXXX")
mkdir -m 700 "$BACKUP/dashboard_static"
for f in "${FILES[@]}"; do
  if [[ ! -e "$DEST/$f" && ! -L "$DEST/$f" && " ${NEW_FILES[*]} " == *" $f "* ]]; then
    touch "$BACKUP/$f.absent"; continue
  fi
  [[ -f "$DEST/$f" && ! -L "$DEST/$f" ]] || { echo "Missing installed file: $f"; exit 1; }
  cp -p -- "$DEST/$f" "$BACKUP/$f"
done
SERVICE=0
TUNNEL=0
if systemctl --user is-active --quiet wsl-dev-harness.service 2>/dev/null; then
  SERVICE=1
  if systemctl --user is-active --quiet wsl-dev-harness-tunnel.service; then TUNNEL=1; fi
fi
stop_server() {
  if [[ "$SERVICE" == 1 ]]; then
    if [[ "$TUNNEL" == 1 ]]; then systemctl --user stop wsl-dev-harness-tunnel.service || return 1; fi
    systemctl --user stop wsl-dev-harness.service || return 1
  else
    [[ -f "$STATE/server.pid" ]] || { echo 'Missing PID file; refusing to stop unknown process' >&2; return 1; }
    local pid
    pid=$(cat "$STATE/server.pid") || return 1
    [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || return 1
    if kill -0 "$pid" 2>/dev/null; then
      grep -aqF "$DEST/server.py" "/proc/$pid/cmdline" || { echo 'PID does not match harness' >&2; return 1; }
      kill -TERM "$pid" || return 1
      for _ in {1..40}; do kill -0 "$pid" 2>/dev/null || break; sleep .25; done
      if kill -0 "$pid" 2>/dev/null; then echo 'Server did not stop; abort' >&2; return 1; fi
    fi
  fi
}
probe_server() {
  for _ in {1..15}; do
    "$DEST/.venv/bin/python" "$DEST/probe.py" && return 0
    sleep 1
  done
  echo 'MCP readiness failed after 15 attempts; final diagnostic:' >&2
  "$DEST/.venv/bin/python" "$DEST/probe.py" --verbose >&2 || true
  return 1
}
probe_tunnel() {
  local url
  for _ in {1..30}; do
    url=$(cat "$HOME/.local/share/openai-tunnel/health.url" 2>/dev/null || true)
    if [[ "$url" =~ ^http://127\.0\.0\.1:[0-9]+$ ]] && curl -fsS --max-time 3 "$url/readyz"; then echo; return 0; fi
    sleep 1
  done
  return 1
}
restart() {
  if [[ "$SERVICE" == 1 ]]; then
    systemctl --user start wsl-dev-harness.service || return 1
    probe_server || return 1
    if [[ "$TUNNEL" == 1 ]]; then
      systemctl --user start wsl-dev-harness-tunnel.service || return 1
      probe_tunnel || return 1
    fi
  else
    bash "$DEST/start-server.sh" || return 1
    if [[ -f "$HOME/.local/share/openai-tunnel/health.url" ]]; then
      echo 'Manual tunnel mode: check readiness; a local tunnel restart may be needed.'
    fi
  fi
}
restore_release() {
  local f temp
  stop_server || return 1
  for f in "${FILES[@]}"; do
    if [[ -f "$BACKUP/$f.absent" ]]; then
      [[ ! -L "$DEST/$f" ]] || return 1
      rm -f -- "$DEST/$f" || return 1
      continue
    fi
    [[ ! -L "$DEST/dashboard_static" ]] || return 1
    mkdir -p -- "$(dirname -- "$DEST/$f")" || return 1
    temp=$(mktemp "$DEST/.rollback.XXXXXXXX") || return 1
    cp -p -- "$BACKUP/$f" "$temp" || return 1
    mv -T -- "$temp" "$DEST/$f" || return 1
  done
  restart || return 1
}
if ! stop_server; then
  echo "STOP: service could not be safely stopped. Backup: $BACKUP" >&2
  exit 1
fi
if bash "$SRC/upgrade.sh" && restart; then
  echo "Deployment complete. Previous release: $BACKUP"
  echo 'Refresh ChatGPT MCP tools. Existing config and credentials preserved.'
  exit 0
fi
echo "New release failed; restoring previous installed files from $BACKUP" >&2
if restore_release; then
  echo 'ROLLBACK_OK: previous release restored and probed; deployment did not succeed.' >&2
else
  echo "ROLLBACK_FAILED: inspect service journal and backup $BACKUP locally." >&2
fi
exit 1
