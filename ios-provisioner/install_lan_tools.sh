#!/usr/bin/env bash
set -euo pipefail
[[ $# -le 1 ]] || { echo 'Usage: bash install_lan_tools.sh [reviewed-apple-ca.pem]' >&2; exit 2; }
if ! command -v pkg-config >/dev/null || ! pkg-config --exists 'dbus-1 >= 1.6'; then
  echo 'Installing the D-Bus build requirements for the FIFA provisioner.'
  sudo apt-get update
  sudo apt-get install -y libdbus-1-dev pkg-config
  pkg-config --exists 'dbus-1 >= 1.6'
fi
scratch=$(mktemp -d)
trap 'rm -f -- "$scratch/apple-ca.pem"; rmdir -- "$scratch"' EXIT
if [[ $# == 1 ]]; then
  ca=$(realpath -- "$1")
  [[ -f "$ca" ]]
else
  ca="$scratch/apple-ca.pem"
  python3 - "$ca" <<'PY'
import hashlib
from pathlib import Path
import ssl
import sys
from urllib.request import urlopen

# Apple PKI roots published at https://www.apple.com/certificateauthority/.
roots = (
    ("/appleca/AppleIncRootCertificate.cer", "b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024"),
    ("/certificateauthority/AppleRootCA-G2.cer", "c2b9b042dd57830e7d117dac55ac8ae19407d38e41d88f3215bc3a890444a050"),
    ("/certificateauthority/AppleRootCA-G3.cer", "63343abfb89a6a03ebb57e9b3f5fa7be7c4f5c756f3017b3a8c488c3653e9179"),
)
pem = []
for path, expected in roots:
    with urlopen("https://www.apple.com" + path, timeout=15) as response:
        data = response.read(8192)
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit("Apple PKI root fingerprint mismatch")
    pem.append(ssl.DER_cert_to_PEM_cert(data))
Path(sys.argv[1]).write_text("".join(pem), encoding="ascii")
PY
fi
cd -- "$(dirname -- "$0")"
bash install_zsign.sh
cargo build --release
dir=/usr/local/libexec/wsl-dev-harness/fifa-lan
sudo install -d -o root -g root -m 0755 "$dir"
sudo install -o root -g root -m 0644 prepare.py verify.py windows_lan_update.py setup_lan.py "$dir"
sudo install -o root -g root -m 0644 "$ca" "$dir/apple-ca.pem"
sudo install -o root -g root -m 0755 target/release/harness-ios-provisioner "$dir"
