#!/usr/bin/env bash
set -euo pipefail
umask 077
target=/usr/local/bin/zsign
if [[ -e "$target" || -L "$target" ]]; then
  [[ -f "$target" && -x "$target" && ! -L "$target" ]] || { echo 'Existing zsign path requires administrator review.' >&2; exit 2; }
  "$target" --version
  exit 0
fi
[[ "$(uname -s):$(uname -m)" == Linux:x86_64 ]] || { echo 'The verified zsign package requires Linux x86_64.' >&2; exit 2; }
scratch=$(mktemp -d)
stage=
cleanup() {
  if [[ -n "$stage" ]]; then sudo rm -f -- "$stage"; fi
  rm -f -- "$scratch/zsign.tar.gz" "$scratch/zsign"
  rmdir -- "$scratch"
}
trap cleanup EXIT
curl -fsSL --proto '=https' --max-time 60 \
  https://github.com/zhlynn/zsign/releases/download/v1.1.3/zsign-linux-x86_64.tar.gz \
  -o "$scratch/zsign.tar.gz"
(cd "$scratch" && printf '%s  %s\n' e384af9432a86d72262436f6df32c39d4193a31fcde5349f1ac6c3c293c8b8b2 zsign.tar.gz | sha256sum -c)
tar -xOzf "$scratch/zsign.tar.gz" -- zsign > "$scratch/zsign"
chmod 700 "$scratch/zsign"
"$scratch/zsign" --version
stage=$(sudo mktemp /usr/local/bin/.fifa-zsign.XXXXXXXX)
sudo install -o root -g root -m 0755 "$scratch/zsign" "$stage"
sudo ln -T -- "$stage" "$target"
"$target" --version
