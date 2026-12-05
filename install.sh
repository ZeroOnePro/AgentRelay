#!/usr/bin/env bash
set -euo pipefail
umask 077
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DEST="$HOME/.local/share/wsl-dev-harness"
if [[ -e "$DEST" ]]; then echo 'Existing installation; use upgrade.sh' >&2; exit 1; fi
mkdir -p "$DEST"
install -m 600 "$SRC"/{server.py,probe.py,test_server.py,configure.py,requirements.txt,codex_runtime.py,gpt_supervisor.py,task_finalizer.py,codex_controller.py,test_codex_runtime.py,test_gpt_supervisor.py,test_task_finalizer.py,test_codex_controller.py,codex_launcher.py,test_codex_launcher.py,dashboard_events.py,test_dashboard_events.py,dashboard_auth.py,dashboard_api.py,dashboard_graph.py,dashboard_commands.py,test_dashboard_api.py,test_dashboard_commands.py} "$DEST/"
install -m 700 "$SRC"/{start-server.sh,start-tunnel.sh} "$DEST/"
mkdir -m 700 "$DEST/dashboard_static"
install -m 600 "$SRC"/dashboard_static/{index.html,app.css,app.js,api.js,flow.js,inspector.js} "$DEST/dashboard_static/"
python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/python" -m pip install -r "$DEST/requirements.txt"
"$DEST/.venv/bin/python" -m pip freeze > "$DEST/requirements.lock"
(cd "$DEST" && .venv/bin/python -m unittest -v)
mkdir -p "$HOME/.local/share/openai-tunnel"
printf 'Installed: %s\nConfigure projects before starting.\n' "$DEST"
