#!/usr/bin/env bash
set -euo pipefail
umask 077
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DEST="$HOME/.local/share/wsl-dev-harness"
STATE="$HOME/.local/state/wsl-dev-harness"
[[ -d "$DEST/.venv" ]] || { echo 'No old installation; use install.sh'; exit 1; }
if systemctl --user is-active --quiet wsl-dev-harness.service 2>/dev/null; then
  echo 'STOP: stop the systemd MCP service after all jobs finish.' >&2; exit 1
fi
if [[ -f "$STATE/server.pid" ]] && kill -0 "$(cat "$STATE/server.pid")" 2>/dev/null; then
  echo 'STOP: stop the existing server after all jobs finish (see docs/SETUP.md).' >&2; exit 1
fi
BACKUP="$DEST.backup.$(date +%Y%m%d%H%M%S)"
STAGE=$(mktemp -d)
trap 'rm -rf -- "$STAGE"' EXIT
cp "$SRC"/{server.py,probe.py,test_server.py,configure.py,requirements.txt,start-server.sh,start-tunnel.sh,codex_runtime.py,gpt_supervisor.py,task_finalizer.py,codex_controller.py,test_codex_runtime.py,test_gpt_supervisor.py,test_task_finalizer.py,test_codex_controller.py,codex_launcher.py,test_codex_launcher.py,dashboard_events.py,test_dashboard_events.py,dashboard_auth.py,dashboard_api.py,dashboard_graph.py,dashboard_commands.py,test_dashboard_api.py,test_dashboard_commands.py} "$STAGE/"
mkdir -m 700 "$STAGE/dashboard_static"
cp "$SRC"/dashboard_static/{index.html,app.css,app.js,api.js,flow.js,inspector.js} "$STAGE/dashboard_static/"
(
  TEST_ROOT=$(mktemp -d)
  trap 'rm -rf -- "$TEST_ROOT"' EXIT
  mkdir -m 700 "$TEST_ROOT/workspace" "$TEST_ROOT/state"
  export DEV_HARNESS_CONFIG="$TEST_ROOT/config.json" DEV_HARNESS_STATE="$TEST_ROOT/state"
  export DEV_HARNESS_WORKSPACE="$TEST_ROOT/workspace" DEV_HARNESS_PROJECTS=""
  printf '{}\n' > "$DEV_HARNESS_CONFIG"
  cd "$STAGE"
  "$DEST/.venv/bin/python" -m unittest -v
)
"$DEST/.venv/bin/python" -c 'from importlib.metadata import version; assert version("mcp") == "1.30.0", "MCP version differs; use a fresh venv or install requirements.txt locally"'
[[ ! -L "$DEST/dashboard_static" ]] || { echo 'Unsafe installed dashboard asset directory'; exit 1; }
mkdir -m 700 "$BACKUP" "$BACKUP/dashboard_static"
mkdir -m 700 -p "$DEST/dashboard_static"
for f in server.py probe.py test_server.py configure.py requirements.txt start-server.sh start-tunnel.sh codex_runtime.py gpt_supervisor.py task_finalizer.py codex_controller.py test_codex_runtime.py test_gpt_supervisor.py test_task_finalizer.py test_codex_controller.py codex_launcher.py test_codex_launcher.py dashboard_events.py test_dashboard_events.py dashboard_auth.py dashboard_api.py dashboard_graph.py dashboard_commands.py test_dashboard_api.py test_dashboard_commands.py dashboard_static/index.html dashboard_static/app.css dashboard_static/app.js dashboard_static/api.js dashboard_static/flow.js dashboard_static/inspector.js; do
  if [[ -f "$DEST/$f" ]]; then cp -p "$DEST/$f" "$BACKUP/$f"; fi
  case "$f" in *.sh) mode=700;; *) mode=600;; esac
  install -m "$mode" "$STAGE/$f" "$DEST/$f"
done
printf 'Upgraded. Old files: %s\nConfigure projects, then start server.\n' "$BACKUP"
