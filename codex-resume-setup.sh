#!/usr/bin/env bash
# Resume the previously failed local activation without redownloading Codex.
set -euo pipefail
umask 077
REPO="$HOME/workspace/WSL-Dev-Harness"
BASE="$HOME/.local/share/wsl-dev-harness-codex"
CONFIG="$HOME/.config/wsl-dev-harness/config.json"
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
import sys, json, hashlib, time, tempfile, shutil, urllib.request, re
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import codex_runtime
root=Path(sys.argv[2])
config=json.loads(Path(sys.argv[3]).read_text())
launcher=root/"codex_launcher.py"
local=json.loads((root/"codex_launcher.json").read_text())
base=config["model_agent"]["model"]
assert config["model_agent"]["provider"]=="ollama"
assert base.startswith("qwen") and "cloud" not in base.lower() and "remote" not in base.lower()
assert hashlib.sha256((root/"codex").read_bytes()).hexdigest()==local["codex_sha256"],"Native binary changed"
def api(path,payload=None):
    req=urllib.request.Request("http://127.0.0.1:11434"+path,data=None if payload is None else json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    return json.load(urllib.request.urlopen(req,timeout=30))
def tags():
    return {m["name"]:m for m in api("/api/tags")["models"] if not m.get("remote_model") and not m.get("remote_host")}
installed=tags()
assert base in installed,"Local Qwen unavailable"
ctx=32768
base_digest=installed[base]["digest"].removeprefix("sha256:")
assert re.fullmatch(r"[0-9a-f]{64}",base_digest)
# A dedicated local model tag keeps the existing model and running jobs unchanged.
model=base if re.fullmatch(r"qwen[^:]*:codex-ctx32k-[0-9a-f]{16}",base) else base.split(":")[0]+":codex-ctx32k-"+base_digest[:16]
if model not in installed:
    import subprocess, os
    with tempfile.TemporaryDirectory(prefix="codex-modelfile-") as d:
        mf=Path(d)/"Modelfile"
        mf.write_text(f"FROM {base}\nPARAMETER num_ctx {ctx}\n")
        subprocess.run(["ollama","create",model,"-f",str(mf)],check=True,env={**os.environ,"OLLAMA_HOST":"http://127.0.0.1:11434"})
    installed=tags()
assert model in installed,"Context-specific local model unavailable"
show=api("/api/show",{"model":model})
assert re.search(r"(?m)^num_ctx\s+32768\s*$",show.get("parameters","")),"Ollama model num_ctx is not 32768"
assert "tools" in show.get("capabilities",[]),"Qwen model does not advertise tools"
model_digest=installed[model]["digest"].removeprefix("sha256:")
assert re.fullmatch(r"[0-9a-f]{64}",model_digest)
local.update(model=model,context_window=ctx,allow_model_rotation=True)
(root/"codex_launcher.json").write_text(json.dumps(local,indent=2))
(root/"codex_launcher.json").chmod(0o600)
print("LOCAL_MODEL:",model,flush=True)
print("CONTEXT_WINDOW:",ctx,flush=True)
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
(root/"validated-model.json").write_text(json.dumps({"model":model,"digest":model_digest,"context_window":ctx,"source":{"name":base,"digest":base_digest}}))
(root/"validated-model.json").chmod(0o600)
print("PASS: NATIVE_CODEX_QWEN_EDIT_AND_RESUME",flush=True)
PY

# Only after the actual native smoke test passes.
git -C "$REPO" fetch origin main
MAIN=$(git -C "$REPO" rev-parse FETCH_HEAD)
if [[ "$MAIN" != "$COMMIT" ]]; then
    if ! git -C "$REPO" merge-base --is-ancestor "$MAIN" "$COMMIT"; then
        printf 'STOP: main contains unmerged work: %s\n' "$MAIN"
        exit 1
    fi
    git -C "$REPO" push origin "$COMMIT:refs/heads/main"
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
validated=json.loads((launcher.parent/"validated-model.json").read_text())
agent=cfg["model_agent"]
agent.update(model=validated["model"],model_digest=validated["digest"],num_ctx=validated["context_window"])
update=agent.setdefault("auto_update",{})
update.update(enabled=True,auto_promote=True,native_rotation=True,retire_previous=True,interval_hours=24)
if validated["source"]["name"]!=validated["model"]:update["initial_source"]=validated["source"]
for k,v in {"max_model_gb":24,"reserve_disk_gb":25,"max_downloads_per_week":2,"prefer_gpu_resident":True,"gpu_candidate_gb":13}.items():update.setdefault(k,v)
cfg["codex_backend"]={"enabled":True,"launcher":str(launcher),"launcher_sha256":hashlib.sha256(launcher.read_bytes()).hexdigest()}
fd,tmp=tempfile.mkstemp(dir=path.parent)
with os.fdopen(fd,"w") as f:
    json.dump(cfg,f,indent=2);f.flush();os.fsync(f.fileno())
os.chmod(tmp,0o600);os.replace(tmp,path)
PY
# Configure before re-enabling the automatic deployment timer.
python3 deployment-supervisor.py --enable-auto-main "$COMMIT" "$RID"
python3 deployment-supervisor.py --approve-and-enqueue "$RID"
printf '\nCODEX_LOCAL_SETUP_COMPLETE\nTARGET_VERSION: 0.11.26\nRELEASE_ID: %s\n' "$RID"
