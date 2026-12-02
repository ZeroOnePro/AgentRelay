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
ACCEPT_DRIFT="${2:-}"
[[ -z "$ACCEPT_DRIFT" || "$ACCEPT_DRIFT" == "--accept-observed-server-drift" ]] || exit 2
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
"$PY" - "$RELEASE" "$REPO" "$LIVE" "$FAILED" "$ACCEPT_DRIFT" <<'PYCODE'
import asyncio,difflib,fcntl,hashlib,json,os,runpy,subprocess,sys,tempfile
from pathlib import Path
release,repo=map(Path,sys.argv[1:3]); live_commit,failed,allow_drift=sys.argv[3:]
ops=runpy.run_path(str(release/'deployment-supervisor.py'))
state=ops['STATE']; install=ops['INSTALL']
assert ops['services_ready'](), 'Live services not active'
with (state/'supervisor.lock').open('a') as outer, (state/'deployment-admission.lock').open('a') as gate:
    fcntl.flock(outer,fcntl.LOCK_EX|fcntl.LOCK_NB)
    fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
    # Recovery is explicitly scoped to the seven locally observed installed
    # files; an operator may replace an exact drifted runtime, not trust it
    # as an approved release. Preserve all observed bytes for rollback.
    runtime=('server.py','probe.py','test_server.py','configure.py','requirements.txt','start-server.sh','start-tunnel.sh')
    observed=json.loads('{"configure.py":"727e81f545d2448c8d28ada66e8209cd0d0899d3af47c71686a83c8a4f1e009c","probe.py":"98dc2e343cc3acbed83a39d85af8849394972abd89cd4b3008bb145c271313ae","requirements.txt":"4fe75062c5d424bbc86a8cd58c63ab19aeffe4f0a0e100022252c8032e12ee5b","server.py":"980daa0132554bd92f150357c9fa708a6c5cbcdb0b896a504ed41582ac37564b","start-server.sh":"dc355335d5f34630bf46ab19e5dfae129517b4b198972e37ec661612ad9da085","start-tunnel.sh":"c97a75a4a91ad323cb29c471709fd6638cb24abb6c08e8cf9da2684d931a3e75","test_server.py":"8350c0907ea17f861601ecfc6b19a44e8733d30d8bdb9a2928124e7ac909915e"}')
    installed_data={n:ops['bytes_for'](install/n) for n in runtime}
    installed={n:ops['sha'](data) for n,data in installed_data.items()}
    if installed!=observed:
        print('INSTALLED_RUNTIME_SHA256:',json.dumps(installed,sort_keys=True),flush=True)
        raise RuntimeError('Installed runtime changed again; refusing to approve unobserved bytes')
    previous='f98859f028a776cb84e6338c620a5a19c06dde6ed2c65e8303db449afa081be3'
    receipt=ops['record'](state/'deploy-queue'/(previous+'.json'))
    assert receipt.get('id')==previous and receipt.get('status')=='succeeded' and receipt.get('exit_code')==0 and receipt.get('installed_version')=='0.11.25','Expected previous successful deployment receipt missing'
    prior=ops['release_path'](state,previous)
    manifest=ops['record'](prior/'manifest.json')
    hashes=manifest['files']
    assert manifest['id']==previous and ops['sha'](json.dumps(hashes,sort_keys=True,separators=(',',':')).encode())==previous,'Previous approved manifest digest mismatch'
    assert set(runtime)<=set(hashes) and set(p.name for p in prior.iterdir())==set(hashes)|{'manifest.json'},'Previous archive file set mismatch'
    assert all(Path(n).name==n and n not in ('.','..') and isinstance(h,str) and ops['HEX'].fullmatch(h) for n,h in hashes.items()),'Invalid previous manifest'
    assert all(ops['sha'](ops['bytes_for'](prior/n))==h for n,h in hashes.items()),'Previous approved archive bytes changed'
    drift=[n for n in runtime if installed[n]!=hashes[n]]
    print('PREVIOUS_APPROVED_RELEASE:',previous,flush=True)
    print('INSTALLED_DRIFT:',json.dumps(drift),flush=True)
    assert set(drift)<= {'server.py'},'Unexpected installed drift outside server.py'
    if drift:
        assert allow_drift=='--accept-observed-server-drift','Explicit local acceptance of the exact observed server.py replacement is required'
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
        # Store a byte-for-byte private copy and a reviewable diff before
        # releasing admission. Never rewrite the historical approved release.
        backup=Path(tempfile.mkdtemp(prefix='pre-codex-observed-runtime-',dir=state))
        for name,data in installed_data.items():
            with (backup/name).open('xb') as out:
                out.write(data);out.flush();os.fsync(out.fileno())
            assert ops['sha'](ops['bytes_for'](backup/name))==installed[name]
        diff=''.join(difflib.unified_diff(
            ops['bytes_for'](prior/'server.py').decode('utf-8').splitlines(keepends=True),
            installed_data['server.py'].decode('utf-8').splitlines(keepends=True),
            fromfile='approved/server.py',tofile='observed/server.py'))
        (backup/'server-drift.diff').write_text(diff)
        ops['atomic_json'](backup/'recovery-evidence.json',{'failed_release':failed,'previous_approved_release':previous,'observed_hashes':installed,'approved_hashes':{n:hashes[n] for n in runtime},'drift':drift,'local_explicit_acceptance':bool(drift)})
        assert all(ops['sha'](ops['bytes_for'](install/n))==installed[n] for n in runtime),'Installed runtime changed during snapshot'
        print('PRESERVED_RUNTIME_BACKUP:',backup,flush=True)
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
