#!/usr/bin/env bash
set -euo pipefail
# Locate an already installed JDK and matching cached Gradle. No downloads.
[[ $# -eq 1 ]] || { echo 'Usage: bash prepare-java-auto.sh PROJECT' >&2; exit 1; }
PROJECT=$1
CONF="$HOME/.config/wsl-dev-harness/config.json"
WORK=$(python3 - "$CONF" "$PROJECT" <<'PY'
import json,sys
from pathlib import Path
c=json.loads(Path(sys.argv[1]).read_text())
assert sys.argv[2] in c['projects'], 'project not allowlisted'
print(Path(c['workspace']).expanduser()/sys.argv[2])
PY
)
JDK="$HOME/.local/share/wsl-dev-harness-runtime/$PROJECT/jdk"
if [[ -d "$JDK" ]]; then
  echo "Staged runtime already exists. Inspect config and use it or move it aside locally after stopping jobs."
  exit 0
fi
if [[ -n "${JAVA_HOME:-}" && -x "${JAVA_HOME:-}/bin/javac" ]]; then
  JDK="$JAVA_HOME"
else
  JAVAC=$(command -v javac || true)
  [[ -n "$JAVAC" ]] || { echo 'No installed javac found; install/provision a project-compatible JDK locally.' >&2; exit 1; }
  JDK=$(dirname "$(dirname "$(realpath "$JAVAC")")")
fi
VERSION=$(sed -nE 's/.*gradle-([0-9.]+)-(bin|all)\.zip.*/\1/p' "$WORK/gradle/wrapper/gradle-wrapper.properties")
[[ -n "$VERSION" ]]
GH="${GRADLE_USER_HOME:-$HOME/.gradle}"
GRADLE=""
if command -v gradle >/dev/null; then
  CANDIDATE=$(dirname "$(dirname "$(realpath "$(command -v gradle)")")")
  if [[ "$(basename "$CANDIDATE")" == "gradle-$VERSION" && -x "$CANDIDATE/bin/gradle" ]]; then GRADLE="$CANDIDATE"; fi
fi
if [[ -z "$GRADLE" && -d "$GH/wrapper/dists" ]]; then
  GRADLE=$(find "$GH/wrapper/dists" -maxdepth 5 -type d -name "gradle-$VERSION" -print -quit)
fi
[[ -n "$GRADLE" && -x "$GRADLE/bin/gradle" ]] || { echo "Gradle $VERSION not installed/cached. Provision using the trusted project's normal Gradle process first." >&2; exit 1; }
BASE=$(cd "$(dirname "$0")" && pwd)
echo "Staging JDK=$JDK Gradle=$GRADLE"
if [[ -d "$GH/caches/modules-2" ]]; then
  bash "$BASE/prepare-java.sh" "$PROJECT" "$JDK" "$GRADLE" "$GH/caches/modules-2"
else
  bash "$BASE/prepare-java.sh" "$PROJECT" "$JDK" "$GRADLE"
fi
