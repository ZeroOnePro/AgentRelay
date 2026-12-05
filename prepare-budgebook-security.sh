#!/usr/bin/env bash
# Local operator opt-in. Fetch only public scanner binaries and advisory databases.
# No production paths, credentials, finance containers, or project data are read.
set -euo pipefail
umask 077
test "$(uname -m)" = x86_64
ROOT="$HOME/.local/share/wsl-dev-harness-runtime/BudgeBook"
PROFILE=security-20261129
DEST="$ROOT/$PROFILE"
HARNESS="$HOME/workspace/WSL-Dev-Harness"
test -d "$ROOT" && test ! -L "$ROOT"
test ! -e "$DEST" && test ! -L "$DEST"
TMP="$(mktemp -d "$ROOT/.security-stage-XXXXXXXX")"
trap 'rm -rf -- "$TMP"' EXIT
mkdir -m 700 "$TMP/stage" "$TMP/stage/bin" "$TMP/stage/trivy-cache" "$TMP/stage/osv-cache" "$TMP/home"
cd "$TMP"

fetch() {
    local url="$1" digest="$2" file="$3"
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 600 --output "$file" "$url"
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check -
}

fetch https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb gitleaks.tar.gz
tar -xOf gitleaks.tar.gz gitleaks > "$TMP/stage/bin/gitleaks"
fetch https://github.com/aquasecurity/trivy/releases/download/v0.76.2/trivy_0.76.2_Linux-64bit.tar.gz bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf trivy.tar.gz
tar -xOf trivy.tar.gz trivy > "$TMP/stage/bin/trivy"
fetch https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_amd64 fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8 osv-scanner
install -m 700 osv-scanner "$TMP/stage/bin/osv-scanner"
fetch https://github.com/koalaman/shellcheck/releases/download/v0.11.0/shellcheck-v0.11.0.linux.x86_64.tar.xz 8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198 shellcheck.tar.xz
tar -xJOf shellcheck.tar.xz shellcheck-v0.11.0/shellcheck > "$TMP/stage/bin/shellcheck"
chmod 700 "$TMP/stage/bin/"*

# Use a fresh HOME and minimal environment; no host registry credentials or project data.
for tool in gitleaks trivy osv-scanner shellcheck; do
    env -i HOME="$TMP/home" PATH=/usr/bin:/bin LANG=C.UTF-8 "$TMP/stage/bin/$tool" --version
done
env -i HOME="$TMP/home" PATH=/usr/bin:/bin LANG=C.UTF-8 "$TMP/stage/bin/trivy" image --cache-dir "$TMP/stage/trivy-cache" --download-db-only --skip-version-check
env -i HOME="$TMP/home" PATH=/usr/bin:/bin LANG=C.UTF-8 "$TMP/stage/bin/trivy" image --cache-dir "$TMP/stage/trivy-cache" --download-java-db-only --skip-version-check
for ecosystem in npm Maven PyPI; do
    mkdir -p "$TMP/stage/osv-cache/osv-scalibr/$ecosystem"
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 600 \
        --output "$TMP/stage/osv-cache/osv-scalibr/$ecosystem/all.zip" \
        "https://osv-vulnerabilities.storage.googleapis.com/$ecosystem/all.zip"
    unzip -tq "$TMP/stage/osv-cache/osv-scalibr/$ecosystem/all.zip" >/dev/null
done
date -u +%FT%TZ > "$TMP/stage/db-fetched-at.txt"
printf '%s\n' '{"bins":["bin"],"executables":["gitleaks","trivy","osv-scanner","shellcheck"],"env":{"OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY":"/toolchains/security-20261129/osv-cache"}}' > "$TMP/profile.json"
mv -T --no-clobber "$TMP/stage" "$DEST"
test ! -e "$TMP/stage"
cd "$HARNESS"
"$HOME/.local/share/wsl-dev-harness/.venv/bin/python" local-preflight.py --register-runtime-profile BudgeBook "$PROFILE" "$TMP/profile.json"
echo "SECURITY_RUNTIME_READY: $PROFILE"
