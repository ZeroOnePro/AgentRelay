#!/usr/bin/env bash
set -euo pipefail
umask 077
url=https://127.0.0.1:16969
root="$HOME/.local/share/fifa-anisette-v3"
case "$*" in ""|--check) ;; *) echo "Usage: bash install_local_anisette.sh [--check]" >&2; exit 2;; esac
[[ "$(uname -m)" == x86_64 ]] || { echo 'An x86_64 Linux runtime is required.' >&2; exit 2; }
for cmd in curl openssl python3 sha256sum; do command -v "$cmd" >/dev/null; done
mkdir -p "$HOME/.local/share"
stage=$(mktemp -d "$HOME/.local/share/.fifa-anisette-build.XXXXXXXX")
pid=
cleanup() {
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
  rm -rf -- "$stage"
}
trap cleanup EXIT
if [[ $# == 1 ]]; then root="$stage/server"; fi
check_binary() {
  (cd "$1" && printf '%s  %s\n' 166c0d603b87fe52da945721881b0f51bd8c0aafd43f04d07524b1c90e94e193 omnisette-server | sha256sum -c)
}
if [[ ! -e "$root" && ! -L "$root" ]]; then
  fresh="$stage/server"
  mkdir -m 700 "$fresh"
  curl -fsSL --proto '=https' --max-time 120 \
    https://github.com/SideStore/omnisette-server/releases/download/0.2.0/omnisette-server-linux-x86_64 \
    -o "$fresh/omnisette-server"
  check_binary "$fresh"
  chmod 700 "$fresh/omnisette-server"
  curl -fsSL --proto '=https' --max-time 180 \
    https://apps.mzstatic.com/content/android-apple-music-apk/applemusic.apk -o "$stage/applemusic.apk"
  python3 - "$stage/applemusic.apk" "$fresh" <<'PY'
import re, shutil, sys
from pathlib import Path
from zipfile import ZipFile
out = Path(sys.argv[2])
with ZipFile(sys.argv[1]) as archive:
    libraries = [x for x in archive.infolist() if re.fullmatch(r"lib/x86_64/lib[A-Za-z0-9_.-]+\.so", x.filename)]
    if not {"libCoreADI.so", "libstoreservicescore.so"} <= {Path(x.filename).name for x in libraries}:
        raise SystemExit("Required Apple libraries are absent")
    for item in libraries:
        target = out / item.filename
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with archive.open(item) as source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
PY
  openssl req -x509 -newkey rsa:3072 -nodes -days 825 -sha256 -subj '/CN=FIFA Anisette local CA' \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "$stage/ca.key" -out "$fresh/ca.pem" 2>/dev/null
  openssl req -new -newkey rsa:2048 -nodes -sha256 -subj '/CN=127.0.0.1' \
    -keyout "$fresh/server.key" -out "$stage/server.csr" 2>/dev/null
  printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'extendedKeyUsage=serverAuth' 'subjectAltName=IP:127.0.0.1' > "$stage/extensions"
  openssl x509 -req -in "$stage/server.csr" -CA "$fresh/ca.pem" -CAkey "$stage/ca.key" -CAcreateserial \
    -CAserial "$stage/ca.srl" -days 730 -sha256 -extfile "$stage/extensions" -out "$fresh/server.pem" 2>/dev/null
  cat /etc/ssl/certs/ca-certificates.crt "$fresh/ca.pem" > "$fresh/ca-bundle.pem"
  if [[ $# == 0 ]]; then mv -T --no-clobber "$fresh" "$root"; [[ ! -e "$fresh" ]]; fi
fi
[[ -d "$root" && ! -L "$root" && -O "$root" ]] || { echo 'Invalid local Anisette directory.' >&2; exit 2; }
check_binary "$root"
if [[ $# == 1 ]]; then
  (cd "$root" && exec ./omnisette-server --ip 127.0.0.1 --https-port 16969 --skip-http-bind --private-key server.key --cert-chain server.pem --workers 1 --log-level warn) >"$stage/server.log" 2>&1 &
  pid=$!
else
  unit_dir="$HOME/.config/systemd/user"
  mkdir -p "$unit_dir"
  unit="$unit_dir/fifa-anisette-v3.service"
  cat > "$stage/fifa-anisette-v3.service" <<'UNIT'
[Unit]
Description=FIFA local Anisette v3 HTTPS endpoint

[Service]
Type=simple
WorkingDirectory=%h/.local/share/fifa-anisette-v3
ExecStart=%h/.local/share/fifa-anisette-v3/omnisette-server --ip 127.0.0.1 --https-port 16969 --skip-http-bind --private-key server.key --cert-chain server.pem --workers 1 --log-level warn
UMask=0077
NoNewPrivileges=yes
Restart=on-failure

[Install]
WantedBy=default.target
UNIT
  if [[ ! -e "$unit" && ! -L "$unit" ]]; then install -m 600 "$stage/fifa-anisette-v3.service" "$unit"; fi
  [[ ! -L "$unit" ]] && cmp -s "$unit" "$stage/fifa-anisette-v3.service" || { echo 'Existing service unit differs.' >&2; exit 2; }
  systemctl --user daemon-reload
  systemctl --user enable --now fifa-anisette-v3.service
fi
for attempt in {1..20}; do
  if curl -fsS --noproxy '*' --max-time 2 --cacert "$root/ca.pem" "$url/v3/client_info" -o "$stage/client.json" 2>/dev/null; then
    python3 - "$stage/client.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as response:
    result = json.load(response)
if not all(isinstance(result.get(x), str) and result[x] for x in ("client_info", "user_agent")):
    raise SystemExit("Unexpected Anisette v3 response")
PY
    python3 - "$root/ca.pem" <<'PY'
import base64, os, socket, ssl, sys
context = ssl.create_default_context(cafile=sys.argv[1])
key = base64.b64encode(os.urandom(16)).decode("ascii")
with socket.create_connection(("127.0.0.1", 16969), timeout=4) as raw:
    with context.wrap_socket(raw, server_hostname="127.0.0.1") as connection:
        connection.sendall((
            "GET /v3/provisioning_session HTTP/1.1\r\nHost: 127.0.0.1:16969\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n\r\n").encode("ascii"))
        with connection.makefile("rb") as response:
            if not response.readline(512).startswith(b"HTTP/1.1 101 "):
                raise SystemExit("Anisette v3 WSS upgrade failed")
PY
    if [[ $# == 1 && "${ANISETTE_RUN_RUST_TEST:-}" == 1 ]]; then
      SSL_CERT_FILE="$root/ca-bundle.pem" NO_PROXY=127.0.0.1 cargo test --test anisette_tls
    fi
    printf '%s\n' "$url"
    exit 0
  fi
  if [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null; then break; fi
  sleep 1
done
if [[ $# == 1 ]]; then cat "$stage/server.log" >&2; fi
echo 'Local Anisette HTTPS did not pass its health check.' >&2
exit 1
