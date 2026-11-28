#!/usr/bin/env bash
set -euo pipefail
umask 077
# Run locally, not via MCP. Only staged JDK, Gradle distribution, dependency cache are mounted.
PROJECT=$1
[[ "$PROJECT" =~ ^[A-Za-z0-9._-]+$ && "$PROJECT" != "." && "$PROJECT" != ".." ]]
CONF="$HOME/.config/wsl-dev-harness/config.json"
WORK=$(python3 - "$CONF" "$PROJECT" <<'PY'
import json,sys
from pathlib import Path
c=json.loads(Path(sys.argv[1]).read_text())
assert sys.argv[2] in c['projects'], 'project not allowlisted'
print(Path(c['workspace']).expanduser()/sys.argv[2])
PY
)
JDK=$2
GRADLE=$3
JDK=$(realpath "$JDK")
GRADLE=$(realpath "$GRADLE")
[[ -x "$JDK/bin/java" && -x "$JDK/bin/javac" && -x "$GRADLE/bin/gradle" ]]
[[ -f "$WORK/gradle/wrapper/gradle-wrapper.properties" ]]
VERSION=$(sed -nE 's/.*gradle-([0-9.]+)-(bin|all)\.zip.*/\1/p' "$WORK/gradle/wrapper/gradle-wrapper.properties")
[[ -n "$VERSION" && "$(basename "$GRADLE")" == "gradle-$VERSION" ]]
BASE="$HOME/.local/share/wsl-dev-harness-runtime"
mkdir -p "$BASE"
DEST="$BASE/$PROJECT"
[[ ! -e "$DEST" && ! -L "$DEST" ]] || { echo "Existing staged runtime; move it aside locally after stopping jobs."; exit 1; }
STAGE=$(mktemp -d "$BASE/.stage.XXXXXXXX")
trap 'rm -rf -- "$STAGE"' EXIT
# Trusted installed runtime only; dereference its installation symlinks.
cp -aL -- "$JDK" "$STAGE/jdk"
cp -a -- "$GRADLE" "$STAGE/gradle"
if [[ $# -ge 4 ]]; then
    CACHE=$(realpath "$4")
    [[ "$(basename "$CACHE")" == "modules-2" && -d "$CACHE" ]]
    mkdir -p "$STAGE/dependency-cache"
    cp -a -- "$CACHE" "$STAGE/dependency-cache/modules-2"
    find "$STAGE/dependency-cache" -type f \( -name '*.lock' -o -name 'gc.properties' \) -delete
fi
"$STAGE/jdk/bin/java" -version
mv -T -- "$STAGE" "$DEST"
python3 - "$CONF" "$PROJECT" <<'PY'
import json,os,sys,tempfile
from pathlib import Path
p=Path(sys.argv[1]); c=json.loads(p.read_text())
c['projects'][sys.argv[2]]['java_runtime']=True
fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='.config-')
with os.fdopen(fd,'w') as f:
    json.dump(c,f,indent=2);f.write('\n')
os.replace(tmp,p)
PY
echo "Runtime staged for $PROJECT. Restart MCP server after active jobs finish."
