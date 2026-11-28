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
(cd "$SRC" && "$DEST/.venv/bin/python" -m unittest -v)
SERVICE=0
TUNNEL=0
if systemctl --user is-active --quiet wsl-dev-harness.service 2>/dev/null; then
  SERVICE=1
  if systemctl --user is-active --quiet wsl-dev-harness-tunnel.service; then
    TUNNEL=1; systemctl --user stop wsl-dev-harness-tunnel.service
  fi
  systemctl --user stop wsl-dev-harness.service
else
  [[ -f "$STATE/server.pid" ]] || { echo 'Missing PID file; refusing to stop unknown process'; exit 1; }
  PID=$(cat "$STATE/server.pid")
  [[ "$PID" =~ ^[0-9]+$ && "$PID" -gt 1 ]]
  if kill -0 "$PID" 2>/dev/null; then
    grep -aqF "$DEST/server.py" "/proc/$PID/cmdline" || { echo 'PID does not match harness'; exit 1; }
    kill -TERM "$PID"
    for _ in {1..40}; do kill -0 "$PID" 2>/dev/null || break; sleep .25; done
    if kill -0 "$PID" 2>/dev/null; then echo 'Server did not stop; abort'; exit 1; fi
  fi
fi
restart() {
  if [[ "$SERVICE" == 1 ]]; then
    systemctl --user start wsl-dev-harness.service
    if [[ "$TUNNEL" == 1 ]]; then systemctl --user start wsl-dev-harness-tunnel.service; fi
    for _ in {1..15}; do "$DEST/.venv/bin/python" "$DEST/probe.py" && return 0; sleep 1; done
    return 1
  else
    bash "$DEST/start-server.sh"
  fi
}
if ! bash "$SRC/upgrade.sh"; then
  echo 'Upgrade failed; attempting to restart installed version. Review backup if needed.' >&2
  restart || true
  exit 1
fi
if ! restart; then
  echo 'New server failed probe. Installation backup is retained; inspect server log before manual rollback.' >&2
  exit 1
fi
echo 'Deployment complete. Refresh ChatGPT MCP tools. Existing config preserved.'
