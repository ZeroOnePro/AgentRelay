#!/usr/bin/env bash
# Recover only the known pre-stop release-test failure and queue a new release.
set -euo pipefail
umask 077
REPO="$HOME/workspace/WSL-Dev-Harness"
BASE="$HOME/.local/share/wsl-dev-harness-codex"
STATE="$HOME/.local/state/wsl-dev-harness"
DEST="$HOME/.local/share/wsl-dev-harness"
PY="$DEST/.venv/bin/python"
OLD="08aa7d01417371982f76fae2edd837a904e161f5"
LIVE="e339e42ed9369b7248d2465a8742d4e026330abb"
FAILED="d9f544dadfd9d7f24ba70dfdec6e254d8c7c187e8e27b50b902a51f1b5652ae0"
COMMIT="${1:?Exact reviewed recovery commit required}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
git -C "$REPO" merge-base --is-ancestor "$OLD" "$COMMIT"
# The native smoke evidence is reusable only because its entire runtime is unchanged.
git -C "$REPO" diff --exit-code "$OLD" "$COMMIT" -- server.py codex_runtime.py codex_controller.py codex_launcher.py task_finalizer.py gpt_supervisor.py
shopt -s nullglob
stages=()
for d in "$BASE"/review.*; do
    [[ -f "$d/runtime/validated-model.json" && -x "$d/runtime/codex" && -d "$d/release" ]] || continue
    head=$(git -C "$d/release" rev-parse HEAD) || continue
    git -C "$REPO" merge-base --is-ancestor "$OLD" "$head" || continue
    git -C "$REPO" merge-base --is-ancestor "$head" "$COMMIT" || continue
    stages+=("$d")
done
(( ${#stages[@]} == 1 )) || { echo "Expected one validated staging directory; found ${#stages[@]}"; exit 1; }
STAGE="${stages[0]}"
RELEASE="$STAGE/release"
RUNTIME="$STAGE/runtime"
[[ -z "$(git -C "$RELEASE" status --porcelain)" ]] || { echo "Staging checkout changed; preserving it";exit 1; }
git -C "$RELEASE" switch --detach "$COMMIT"
# Confirm persisted native evidence and runtime pins before proceeding.
"$PY" - "$RUNTIME" "$RELEASE" <<'PYCODE'
from pathlib import Path
import hashlib,json,sys,urllib.request
root=Path(sys.argv[1]); release=Path(sys.argv[2])
cfg=json.loads((Path.home()/'.config/wsl-dev-harness/config.json').read_text())
validated=json.loads((root/'validated-model.json').read_text())
launcher=root/'codex_launcher.py'
lc=json.loads((root/'codex_launcher.json').read_text())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
assert cfg['codex_backend']['enabled'] is True
assert Path(cfg['codex_backend']['launcher'])==launcher
assert cfg['codex_backend']['launcher_sha256']==sha(launcher)==sha(release/'codex_launcher.py')
assert sha(root/'codex')==lc['codex_sha256']
assert cfg['model_agent']['model']==validated['model']==lc['model']
assert cfg['model_agent']['model_digest']==validated['digest']
assert validated['context_window']==lc['context_window']==32768
tags=json.load(urllib.request.urlopen('http://127.0.0.1:11434/api/tags',timeout=10))['models']
assert any(x.get('name')==validated['model'] and x.get('digest','').removeprefix('sha256:')==validated['digest'] and not x.get('remote_model') and not x.get('remote_host') for x in tags)
print('PASS: existing native smoke runtime and model pins unchanged')
PYCODE

# Reproduce the configuration that previously caused the two failures, in a private fixture.
(
  TEST_ROOT=$(mktemp -d)
  trap 'rm -rf -- "$TEST_ROOT"' EXIT
  mkdir -m 700 "$TEST_ROOT/workspace" "$TEST_ROOT/state"
  export DEV_HARNESS_CONFIG="$TEST_ROOT/config.json" DEV_HARNESS_STATE="$TEST_ROOT/state"
  export DEV_HARNESS_WORKSPACE="$TEST_ROOT/workspace" DEV_HARNESS_PROJECTS=""
  printf '{"codex_backend":{"enabled":true}}\n' > "$DEV_HARNESS_CONFIG"
  cd "$RELEASE"
  "$PY" -m unittest -v test_universal.UniversalTest.test_agent_recovery_scope_and_bounded_replan test_universal.UniversalTest.test_executable_agent_starts_and_requires_original_acceptance test_universal.UniversalTest.test_codex_mode_rejects_unstructured_legacy_agent test_deploy
)
echo 'PASS: active-config regression and pre-stop failure recovery tests'

# Clear only the exact failed drain after proving the previous server is healthy,
# unchanged, and idle, with deployment stopped and both state locks held.
TIMER=wsl-dev-harness-deployment.timer
systemctl --user stop "$TIMER"
trap 'systemctl --user enable --now "$TIMER"' EXIT
if systemctl --user is-active --quiet wsl-dev-harness-deployment.service; then
    echo "Deployment supervisor is active; refusing recovery";exit 1
fi
"$PY" - "$RELEASE" "$REPO" "$LIVE" "$FAILED" <<'PYCODE'
import asyncio,fcntl,hashlib,json,os,runpy,subprocess,sys
from pathlib import Path
release,repo=map(Path,sys.argv[1:3]); live_commit,failed=sys.argv[3:]
ops=runpy.run_path(str(release/'deployment-supervisor.py'))
state=ops['STATE']; install=ops['INSTALL']
assert ops['services_ready'](), 'Live services not active'
with (state/'supervisor.lock').open('a') as outer, (state/'deployment-admission.lock').open('a') as gate:
    fcntl.flock(outer,fcntl.LOCK_EX|fcntl.LOCK_NB)
    fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
    # A Git head may move independently of the last deployed artifact.
    # Verify the installed runtime against its immutable, successful release
    # receipt instead of guessing a Git revision from observed_head.
    runtime=('server.py','probe.py','test_server.py','configure.py','requirements.txt','start-server.sh','start-tunnel.sh')
    installed={n:ops['sha'](ops['bytes_for'](install/n)) for n in runtime}
    verified=None
    for path in sorted((state/'deploy-queue').glob('*.json'),reverse=True):
        receipt=ops['record'](path)
        rid=path.stem
        if not ops['HEX'].fullmatch(rid) or receipt.get('id')!=rid or receipt.get('status')!='succeeded' or receipt.get('exit_code')!=0 or receipt.get('installed_version')!='0.11.25':
            continue
        archive=ops['release_path'](state,rid)
        manifest=ops['record'](archive/'manifest.json')
        hashes=manifest.get('files',{})
        if not isinstance(hashes,dict) or not set(runtime)<=set(hashes):
            continue
        if manifest.get('id')!=rid or ops['sha'](json.dumps(hashes,sort_keys=True,separators=(',',':')).encode())!=rid:
            continue
        if any(hashes[n]!=installed[n] for n in runtime):
            continue
        # Validate every archive entry using the historical manifest schema,
        # not the new release file list (which includes Codex modules).
        if set(p.name for p in archive.iterdir())!=set(hashes)|{'manifest.json'}:
            continue
        if any(Path(n).name!=n or n in ('.','..') or not isinstance(h,str) or not ops['HEX'].fullmatch(h) for n,h in hashes.items()):
            continue
        if any(ops['sha'](ops['bytes_for'](archive/n))!=h for n,h in hashes.items()):
            continue
        verified=rid
        break
    if verified is None:
        print('INSTALLED_RUNTIME_SHA256:',json.dumps(installed,sort_keys=True),flush=True)
        raise RuntimeError('Installed runtime does not match any immutable successful v0.11.25 release; no drain or service changes made')
    print('PASS: installed runtime matches successful approved release',verified,flush=True)
    marker=state/'deployment-drain.json'
    if marker.exists() or marker.is_symlink():
        assert not marker.is_symlink()
        assert ops['record'](marker)['id']==failed,'Unrelated deployment drain'
        req=ops['record'](state/'deploy-queue'/(failed+'.json'))
        assert req['status']=='failed' and req.get('exit_code')==1
        log=(state/'deploy-logs'/(failed+'.log')).read_text(errors='replace')
        assert 'PREFLIGHT_PASS: deploying approved release' in log
        assert 'FAILED (failures=2)' in log
        assert 'test_agent_recovery_scope_and_bounded_replan' in log and 'test_executable_agent_starts_and_requires_original_acceptance' in log
        assert not any(x in log for x in ('Deployment complete.','ROLLBACK_FAILED','New release failed;','STOP: service could not be safely stopped'))
        for p in (state/'deploy-queue').glob('*.json'):
            r=ops['record'](p)
            assert r.get('status') not in ('running','queued','waiting_for_idle'), 'Another release is active'
        live,activity=asyncio.run(ops['local_info']())
        assert live['version']=='0.11.25'
        assert not any(activity.get(k) for k in ('active_jobs','active_agents','active_workflows','model_maintenance'))
        archive=state/('deployment-drain-recovered-'+failed+'.json')
        assert not archive.exists() and not archive.is_symlink()
        marker.rename(archive)
        print('RECOVERED: exact failed pre-stop drain; audit marker preserved')
    else:
        print('No stale drain to recover')
PYCODE
# Fast-forward only; no overwrite of unrelated changes.
MAIN=$(git -C "$REPO" ls-remote origin refs/heads/main | awk '{print $1}')
if [[ "$MAIN" == "$OLD" ]]; then
    git -C "$REPO" push origin "$COMMIT:refs/heads/main"
elif [[ "$MAIN" != "$COMMIT" ]]; then
    echo "Main changed; no force push";exit 1
fi
cd "$RELEASE"
RID=$("$PY" deployment-supervisor.py --plan | "$PY" -c 'import json,sys;print(json.load(sys.stdin)["id"])')
"$PY" deployment-supervisor.py --enable-auto-main "$COMMIT" "$RID"
"$PY" deployment-supervisor.py --approve-and-enqueue "$RID"
printf '\nCODEX_DEPLOYMENT_RECOVERY_QUEUED\nRELEASE_ID: %s\n' "$RID"
