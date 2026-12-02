#!/usr/bin/env bash
# Resume the previously failed local activation without redownloading Codex.
set -euo pipefail
umask 077
REPO="$HOME/workspace/WSL-Dev-Harness"
BASE="$HOME/.local/share/wsl-dev-harness-codex"
CONFIG="$HOME/.config/wsl-dev-harness/config.json"
PARENT="3063197751fed9969b97d9df4301d6c4ba401b51"
INITIAL="8cde60996b846d51df41fcba32e4659ec8990951"
COMMIT="${1:?Pass reviewed commit SHA}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
git -C "$REPO" merge-base --is-ancestor "$INITIAL" "$COMMIT"
shopt -s nullglob
stages=()
for dir in "$BASE"/review.*; do
    [[ -d "$dir/release" && -x "$dir/runtime/codex" && -f "$dir/runtime/codex_launcher.json" ]] || continue
    head=$(git -C "$dir/release" rev-parse HEAD 2>/dev/null) || continue
    git -C "$REPO" merge-base --is-ancestor "$INITIAL" "$head" || continue
    git -C "$REPO" merge-base --is-ancestor "$head" "$COMMIT" || continue
    stages+=("$dir")
done
if (( ${#stages[@]} != 1 )); then
    printf 'Expected one previous staging directory; found %s\n' "${#stages[@]}" >&2
    printf '%s\n' "${stages[@]}" >&2
    exit 1
fi
STAGE="${stages[0]}"
RELEASE="$STAGE/release"
RUNTIME="$STAGE/runtime"
[[ -z "$(git -C "$RELEASE" status --porcelain)" ]] || { echo "Staging checkout contains local changes; preserving it"; exit 1; }
git -C "$RELEASE" switch --detach "$COMMIT"
install -m 700 "$RELEASE/codex_launcher.py" "$RUNTIME/codex_launcher.py"
"$RUNTIME/codex" --version

PYTHONDONTWRITEBYTECODE=1 python3 - "$RELEASE" "$RUNTIME" "$CONFIG" <<'PY'
import sys, json, hashlib, time, tempfile, shutil, urllib.request
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import codex_runtime
root=Path(sys.argv[2])
config=json.loads(Path(sys.argv[3]).read_text())
launcher=root/"codex_launcher.py"
local=json.loads((root/"codex_launcher.json").read_text())
model=local["model"]
assert model==config["model_agent"]["model"]
assert config["model_agent"]["provider"]=="ollama"
assert hashlib.sha256((root/"codex").read_bytes()).hexdigest()==local["codex_sha256"],"Native binary changed"
tags=json.load(urllib.request.urlopen("http://127.0.0.1:11434/api/tags",timeout=10))
assert any(m.get("name")==model and not m.get("remote_model") and not m.get("remote_host") for m in tags["models"]),"Local Qwen unavailable"
print("LOCAL_MODEL:",model,flush=True)
policy={"enabled":True,"launcher":str(launcher),"launcher_sha256":hashlib.sha256(launcher.read_bytes()).hexdigest()}
folder=Path(tempfile.mkdtemp(prefix="codex-smoke-",dir=root))
work=folder/"work";state=folder/"session"
work.mkdir(mode=0o700);state.mkdir(mode=0o700)
source=work/"app.py";source.write_text("value = 1\n")
def check(result):
    print(json.dumps(result),flush=True)
    if result["status"]!="succeeded":
        log=result.get("log")
        if log:print((state/log).read_text(errors="replace")[-6000:],flush=True)
        raise RuntimeError("Native Codex smoke failed")
try:
    first=codex_runtime.run(policy,model,work,state,
       "Edit app.py so its entire content is exactly 'value = 2' followed by a newline. Use terminal tools to verify the file.",
       time.time()+900,lambda:False)
    check(first);assert source.read_text()=="value = 2\n";assert first.get("session_id")
    second=codex_runtime.run(policy,model,work,state,
       "Change app.py to exactly 'value = 3' followed by a newline and verify it.",
       time.time()+900,lambda:False,resume=first["session_id"])
    check(second);assert source.read_text()=="value = 3\n"
except BaseException:
    print("SMOKE_EVIDENCE_DIR:",folder,flush=True)
    raise
else:
    shutil.rmtree(folder)
print("PASS: NATIVE_CODEX_QWEN_EDIT_AND_RESUME",flush=True)
PY

# Only after the actual native smoke test passes.
MAIN=$(git -C "$REPO" ls-remote origin refs/heads/main | awk '{print $1}')
if [[ "$MAIN" == "$PARENT" ]]; then
    git -C "$REPO" push origin "$COMMIT:refs/heads/main"
elif [[ "$MAIN" != "$COMMIT" ]]; then
    echo "STOP: GitHub main changed unexpectedly; no force push";exit 1
fi
cd "$RELEASE"
RID=$(python3 deployment-supervisor.py --plan | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
BACKUP="$CONFIG.before-codex.$(date +%s)"
cp -p "$CONFIG" "$BACKUP"
python3 - "$CONFIG" "$RUNTIME" <<'PY'
import json, hashlib, sys, os, tempfile
from pathlib import Path
path=Path(sys.argv[1]); launcher=Path(sys.argv[2])/"codex_launcher.py"
cfg=json.loads(path.read_text())
cfg["codex_backend"]={"enabled":True,"launcher":str(launcher),"launcher_sha256":hashlib.sha256(launcher.read_bytes()).hexdigest()}
fd,tmp=tempfile.mkstemp(dir=path.parent)
with os.fdopen(fd,"w") as f:
    json.dump(cfg,f,indent=2);f.flush();os.fsync(f.fileno())
os.chmod(tmp,0o600);os.replace(tmp,path)
PY
# Configure before re-enabling the automatic deployment timer.
python3 deployment-supervisor.py --enable-auto-main "$COMMIT" "$RID"
python3 deployment-supervisor.py --approve-and-enqueue "$RID"
printf '\nCODEX_LOCAL_SETUP_COMPLETE\nTARGET_VERSION: 0.11.25\nRELEASE_ID: %s\n' "$RID"
