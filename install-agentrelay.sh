#!/usr/bin/env bash
set -euo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
application="$HOME/.local/share/agentrelay"
configuration="$HOME/.config/agentrelay/config.json"
unit_dir="$HOME/.config/systemd/user"
mode=${1:---stage}

if [[ $# -gt 1 || ${1:---stage} != --stage && ${1:---stage} != --activate && ${1:---stage} != --rollback ]]; then
    printf 'Usage: %s [--stage|--activate|--rollback]\n' "$0" >&2
    exit 2
fi
mkdir -p -- "$application/releases"
exec 9>"$application/install.lock"
flock -n 9

if [[ "$mode" != --rollback ]]; then
    sha=$(git -C "$source_dir" rev-parse --verify HEAD)
    release="$application/releases/$sha"
    if [[ ! -e "$release" ]]; then
        stage=$(mktemp -d "$application/releases/.build.XXXXXXXX")
        cleanup_stage() {
            if [[ -n ${stage:-} && -d "$stage" ]]; then rm -r -- "$stage"; fi
        }
        trap cleanup_stage EXIT
        go_binary=$(command -v -- "${AGENTRELAY_GO:-go}")
        git -C "$source_dir" archive "$sha" agentrelay-go agentrelay.service agentrelay-launch.sh | tar -x -C "$stage"
        (cd -- "$stage/agentrelay-go"
         env -u GOFLAGS -u GOEXPERIMENT GOTOOLCHAIN=local GOENV=off GOWORK=off CGO_ENABLED=1 \
            "$go_binary" build -mod=readonly -buildvcs=false -trimpath -o "$stage/agentrelay" .)
        "$stage/agentrelay" --help >/dev/null 2>&1
        rm -r -- "$stage/agentrelay-go"
        printf '%s\n' "$sha" > "$stage/commit"
        mv -T -- "$stage" "$release"
        stage=
    fi
    printf 'Staged AgentRelay release %s\n' "$sha"
    if [[ "$mode" == --stage ]]; then exit 0; fi
else
    release=$(readlink -f -- "$application/previous")
fi

if [[ ! -f "$configuration" || -L "$configuration" ]]; then
    printf 'Local AgentRelay connector configuration is required at %s\n' "$configuration" >&2
    exit 1
fi
if [[ "$release" != "$application/releases/"* ||
      ( ! -x "$release/agentrelay" && ! -x "$release/venv/bin/python" ) ]]; then
    printf 'Invalid release path\n' >&2
    exit 1
fi
validator="$release/agentrelay"
if [[ ! -x "$validator" ]]; then validator="$application/current/agentrelay"; fi
state=$("$validator" --config "$configuration" --print-state)
mkdir -p -- "$state"
exec 8>>"$state/upgrade.lock"
if ! flock -xn 8; then
    printf 'Active AgentRelay jobs are holding the upgrade lock. Activation deferred.\n' >&2
    exit 1
fi

if [[ "$mode" == --activate ]]; then
    mkdir -p -- "$unit_dir"
    install -m 0700 -- "$release/agentrelay-launch.sh" "$application/launch.next"
    mv -Tf -- "$application/launch.next" "$application/launch"
    install -m 0600 -- "$release/agentrelay.service" "$unit_dir/agentrelay.service.next"
    mv -Tf -- "$unit_dir/agentrelay.service.next" "$unit_dir/agentrelay.service"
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
    if [[ "$mode" == --activate ]]; then systemctl --user enable --quiet agentrelay.service; fi
    exit 0
fi
set_link "$application/current" "$release"
if systemctl --user restart agentrelay.service; then
    for _ in {1..30}; do
        code=$(curl -s -o /dev/null --max-time 1 -w '%{http_code}' -X POST http://127.0.0.1:8771/mcp || true)
        if [[ "$code" == 401 ]] && systemctl --user is-active --quiet agentrelay.service; then
            if [[ -n "$old" && "$old" != "$release" ]]; then set_link "$application/previous" "$old"; fi
            if [[ "$mode" == --activate ]]; then systemctl --user enable --quiet agentrelay.service; fi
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
