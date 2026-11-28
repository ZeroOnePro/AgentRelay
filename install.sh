#!/usr/bin/env bash
set -euo pipefail
umask 077
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DEST="$HOME/.local/share/wsl-dev-harness"
if [[ -e "$DEST" ]]; then echo 'Existing installation; use upgrade.sh' >&2; exit 1; fi
mkdir -p "$DEST"
install -m 600 "$SRC"/{server.py,probe.py,test_server.py,configure.py,requirements.txt} "$DEST/"
install -m 700 "$SRC"/{start-server.sh,start-tunnel.sh} "$DEST/"
python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/python" -m pip install -r "$DEST/requirements.txt"
"$DEST/.venv/bin/python" -m pip freeze > "$DEST/requirements.lock"
(cd "$DEST" && .venv/bin/python -m unittest -v)
mkdir -p "$HOME/.local/share/openai-tunnel"
printf 'Installed: %s\nConfigure projects before starting.\n' "$DEST"
