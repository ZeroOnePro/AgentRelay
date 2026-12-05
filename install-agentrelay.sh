#!/usr/bin/env bash
set -euo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
application="$HOME/.local/share/agentrelay"
configuration="$HOME/.config/agentrelay/config.json"
unit_dir="$HOME/.config/systemd/user"
files=(agentrelay.py agentrelay_mcp.py agentrelay_dashboard.py agentrelay_inspect.py agentrelay_packages.py requirements.txt)

if [[ $# -gt 1 || ${1:---stage} != --stage && ${1:---stage} != --activate && ${1:---stage} != --rollback ]]; then
    printf 'Usage: %s [--stage|--activate|--rollback]\n' "$0" >&2
    exit 2
fi
mkdir -p -- "$application/releases"
exec 9>"$application/install.lock"
flock -n 9

if [[ ${1:---stage} != --rollback ]]; then
    sha=$(git -C "$source_dir" rev-parse --verify HEAD)
    release="$application/releases/$sha"
    if [[ ! -e "$release" ]]; then
        stage=$(mktemp -d "$application/releases/.build.XXXXXXXX")
        cleanup_stage() {
            if [[ -n ${stage:-} && -d "$stage" ]]; then rm -r -- "$stage"; fi
        }
        trap cleanup_stage EXIT
        git -C "$source_dir" archive "$sha" "${files[@]}" | tar -x -C "$stage"
        if [[ -n ${AGENTRELAY_INSTALL_VENV:-} ]]; then
            pinned_python=$(realpath -- "$AGENTRELAY_INSTALL_VENV/bin/python")
            "$AGENTRELAY_INSTALL_VENV/bin/python" -c 'import importlib.metadata as m; assert m.version("mcp") == "1.30.0"'
            if [[ ! -x "$pinned_python" ]]; then exit 1; fi
            ln -s -- "$(realpath -- "$AGENTRELAY_INSTALL_VENV")" "$stage/venv"
        else
            /usr/bin/python3 -m venv "$stage/venv"
            "$stage/venv/bin/python" -m pip --isolated install --disable-pip-version-check -r "$stage/requirements.txt"
        fi
        "$stage/venv/bin/python" "$stage/agentrelay_mcp.py" --help >/dev/null
        printf '%s\n' "$sha" > "$stage/commit"
        mv -T -- "$stage" "$release"
        stage=
    fi
    printf 'Staged AgentRelay release %s\n' "$sha"
    if [[ ${1:---stage} == --stage ]]; then exit 0; fi
else
    release=$(readlink -f -- "$application/previous")
fi

if [[ ! -f "$configuration" || -L "$configuration" ]]; then
    printf 'Local AgentRelay connector configuration is required at %s\n' "$configuration" >&2
    exit 1
fi
if [[ "$release" != "$application/releases/"* || ! -x "$release/venv/bin/python" ]]; then
    printf 'Invalid release path\n' >&2
    exit 1
fi
state=$("$release/venv/bin/python" -c '
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from agentrelay_mcp import private_json
config = private_json(Path(sys.argv[2]))
print(Path(config.get("state", "~/.local/state/agentrelay")).expanduser().resolve())
' "$release" "$configuration")
mkdir -p -- "$state"
exec 8>>"$state/upgrade.lock"
if ! flock -xn 8; then
    printf 'Active AgentRelay jobs are holding the upgrade lock. Activation deferred.\n' >&2
    exit 1
fi

if [[ ${1:---stage} == --activate ]]; then
    mkdir -p -- "$unit_dir"
    git -C "$source_dir" show "$sha:agentrelay.service" > "$unit_dir/agentrelay.service"
    systemctl --user daemon-reload
fi

set_link() {
    local link=$1 target=$2 tmp
    tmp=$(mktemp -d "$application/.link.XXXXXXXX")
    ln -s -- "$target" "$tmp/link"
    mv -Tf -- "$tmp/link" "$link"
    rmdir -- "$tmp"
}

old=$(readlink -- "$application/current" || true)
if [[ "$old" == "$release" ]] && systemctl --user is-active --quiet agentrelay.service; then
    exit 0
fi
set_link "$application/current" "$release"
if systemctl --user restart agentrelay.service; then
    for _ in {1..30}; do
        code=$(curl -s -o /dev/null --max-time 1 -w '%{http_code}' -X POST http://127.0.0.1:8771/mcp || true)
        if [[ "$code" == 401 ]] && systemctl --user is-active --quiet agentrelay.service; then
            if [[ -n "$old" && "$old" != "$release" ]]; then set_link "$application/previous" "$old"; fi
            printf 'AgentRelay listens on 127.0.0.1:8771 and rejects unauthenticated MCP requests\n'
            exit 0
        fi
        sleep 0.5
    done
fi
systemctl --user stop agentrelay.service
if [[ -n "$old" ]]; then
    set_link "$application/current" "$old"
    systemctl --user start agentrelay.service
else
    unlink -- "$application/current"
fi
printf 'AgentRelay health verification failed. Restored the previous service selection.\n' >&2
exit 1
