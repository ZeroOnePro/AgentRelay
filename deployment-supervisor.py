#!/usr/bin/env python3
"""Local deployment supervisor; exact releases or explicitly enabled trusted-main policy."""
import argparse
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HOME=Path.home()
STATE=HOME/'.local/state/wsl-dev-harness'
INSTALL=HOME/'.local/share/wsl-dev-harness'
SUPERVISOR=HOME/'.local/share/wsl-dev-harness-supervisor'
SOURCE=Path(__file__).resolve().parent
# The approval binds all runtime code, deployment scripts, and test imports.
DASHBOARD=('dashboard_events.py','test_dashboard_events.py','dashboard_auth.py','dashboard_api.py',
           'dashboard_graph.py','dashboard_commands.py','test_dashboard_api.py','test_dashboard_commands.py',
           'dashboard_static/index.html','dashboard_static/app.css','dashboard_static/app.js',
           'dashboard_static/api.js','dashboard_static/flow.js','dashboard_static/inspector.js')
FILES=('server.py','probe.py','test_server.py','configure.py','requirements.txt',
       'start-server.sh','start-tunnel.sh','deploy.sh','upgrade.sh','test_deploy.py',
       'test_probe.py','test_verify_local_ops.py','test_local_preflight.py','test_universal.py',
       'test_deployment_supervisor.py','verify-local-ops.py','local-docker-build.py',
       'local-preflight.py','smoke-mcp.py','smoke-universal.py','deployment-supervisor.py',
       'codex_runtime.py','gpt_supervisor.py','task_finalizer.py','codex_controller.py','test_codex_runtime.py','test_gpt_supervisor.py','test_task_finalizer.py','test_codex_controller.py','codex_launcher.py','test_codex_launcher.py',
       )+DASHBOARD
RUNTIME=FILES[:7]+('codex_runtime.py','gpt_supervisor.py','task_finalizer.py','codex_controller.py','test_codex_runtime.py','test_gpt_supervisor.py','test_task_finalizer.py','test_codex_controller.py','codex_launcher.py','test_codex_launcher.py',
                    )+DASHBOARD
HEX=re.compile(r'[a-f0-9]{64}')
ACTIVE={'queued','waiting_for_idle','running'}


def sha(data):return hashlib.sha256(data).hexdigest()


def bytes_for(path):
    if path.is_symlink():raise ValueError('Symlink not allowed: '+path.name)
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>2_000_000:
        raise ValueError('Invalid release file: '+path.name)
    data=path.read_bytes()
    if len(data)>2_000_000:raise ValueError('Release file too large')
    return data


def release_bytes(source):
    if source.is_symlink() or not source.is_dir():raise ValueError('Invalid release directory')
    if (source/'dashboard_static').is_symlink():raise ValueError('Unsafe dashboard asset directory')
    return {name:bytes_for(source/name) for name in FILES}


def manifest_for(data):
    hashes={name:sha(data[name]) for name in FILES}
    rid=sha(json.dumps(hashes,sort_keys=True,separators=(',',':')).encode())
    return {'id':rid,'files':hashes}


def atomic_json(path,data):
    if path.parent.is_symlink() or path.is_symlink():raise ValueError('Unsafe record path')
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.record-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as out:
            json.dump(data,out,sort_keys=True);out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def record(path):
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file() or path.stat().st_size>65536:
        raise ValueError('Invalid record')
    v=json.loads(path.read_text())
    if not isinstance(v,dict):raise ValueError('Invalid record data')
    return v


def release_path(state,rid):
    if not isinstance(rid,str) or not HEX.fullmatch(rid):raise ValueError('Invalid release ID')
    base=state/'approved-releases';path=base/rid
    if base.is_symlink() or path.is_symlink():raise ValueError('Unsafe release path')
    return path


def verify_release(state,rid):
    path=release_path(state,rid)
    approved=record(path/'manifest.json')
    actual=manifest_for(release_bytes(path))
    if actual['id']!=rid or actual!=approved:raise ValueError('Approved release bytes changed')
    files={p.relative_to(path).as_posix() for p in path.iterdir() if p.name!='dashboard_static'}
    files.update(p.relative_to(path).as_posix() for p in (path/'dashboard_static').iterdir())
    if files!=set(FILES)|{'manifest.json'}:
        raise ValueError('Unexpected release file')
    return path,approved


def approve_release(state,source,expected):
    data=release_bytes(source);manifest=manifest_for(data)
    if manifest['id']!=expected:raise ValueError('Reviewed release digest differs; no approval recorded')
    dest=release_path(state,expected)
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if dest.exists():verify_release(state,expected);return manifest
    with tempfile.TemporaryDirectory(prefix='.approval-',dir=dest.parent) as tmp:
        staged=Path(tmp)/'release';staged.mkdir(mode=0o700)
        (staged/'dashboard_static').mkdir(mode=0o700)
        for name,content in data.items():
            p=staged/name
            with p.open('xb') as out:out.write(content)
            p.chmod(0o400)
        atomic_json(staged/'manifest.json',manifest)
        (staged/'manifest.json').chmod(0o400)
        os.rename(staged,dest)
    verify_release(state,expected)
    return manifest


def enqueue_local(state,rid,bootstrap=False):
    verify_release(state,rid)
    queue=state/'deploy-queue';queue.mkdir(mode=0o700,parents=True,exist_ok=True)
    if queue.is_symlink():raise ValueError('Unsafe queue')
    path=queue/(rid+'.json')
    if path.exists():return record(path)
    data={'id':rid,'status':'queued','created_at':time.time(),'local_bootstrap':bool(bootstrap)}
    with path.open('x') as out:
        json.dump(data,out);out.flush();os.fsync(out.fileno())
    return data



AUTO_REPO='ZeroOnePro/WSL-Dev-Harness'
AUTO_URL='https://github.com/'+AUTO_REPO+'.git'
AUTO_REF='refs/heads/main'
OID=re.compile(r'[a-f0-9]{40}')
# Changes to the local deployment authority, installers, dependency set and
# service startup code require a new operator-reviewed policy.
AUTO_PINNED=('deployment-supervisor.py','deploy.sh','upgrade.sh','configure.py',
             'requirements.txt','start-server.sh','start-tunnel.sh')
AUTO_INTERVAL=60

def auto_policy(state):
    p=state/'auto-main-policy.json'
    if not p.exists() and not p.is_symlink():return None
    if p.is_symlink() or p.stat().st_mode&0o077:raise ValueError('Unsafe auto-main policy')
    v=record(p)
    if v.get('enabled') is not True:return None
    if v.get('repository')!=AUTO_REPO or v.get('ref')!=AUTO_REF or not OID.fullmatch(v.get('anchor_commit','')) or not HEX.fullmatch(v.get('anchor_release','')):
        raise ValueError('Invalid auto-main policy')
    pins=v.get('pinned_files')
    if not isinstance(pins,dict) or set(pins)!=set(AUTO_PINNED) or any(not HEX.fullmatch(h) for h in pins.values()):raise ValueError('Invalid auto-main pins')
    if pins['deployment-supervisor.py']!=sha(bytes_for(Path(__file__).resolve())):raise ValueError('Installed supervisor differs from local policy')
    return v

def auto_state(state):
    p=state/'auto-main-status.json'
    return record(p) if p.exists() or p.is_symlink() else {}

def auto_git(args,cache=None,allow_failure=False,limit=2_000_000):
    env={'HOME':str(HOME),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','GIT_CONFIG_NOSYSTEM':'1',
         'GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GH_PROMPT_DISABLED':'1'}
    cmd=['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false',
         '-c','credential.helper=','-c','credential.helper=!/usr/bin/gh auth git-credential',
         '-c','protocol.allow=never','-c','protocol.https.allow=always',
         '-c','http.followRedirects=false','-c','fetch.recurseSubmodules=false','-c','gc.auto=0']
    if cache is not None:cmd+=['--git-dir='+str(cache)]
    with tempfile.TemporaryFile() as out:
        r=subprocess.run([*cmd,*args],env=env,stdout=out,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL,timeout=120)
        if r.returncode:
            if allow_failure and r.returncode==1:return None
            raise ValueError('Trusted-main Git operation failed (exit '+str(r.returncode)+')')
        out.seek(0);data=out.read(limit+1)
        if len(data)>limit:raise ValueError('Git response size limit')
        return data

def auto_read_release(cache,commit):
    if not OID.fullmatch(commit):raise ValueError('Invalid Git commit')
    data={}
    for name in FILES:
        meta=auto_git(['ls-tree',commit,'--',name],cache,limit=2048).decode().strip().split('\t')
        if len(meta)!=2 or meta[1]!=name:raise ValueError('Missing exact release file: '+name)
        fields=meta[0].split()
        if len(fields)!=3 or fields[0] not in ('100644','100755') or fields[1]!='blob' or not OID.fullmatch(fields[2]):raise ValueError('Non-regular release file: '+name)
        size=int(auto_git(['cat-file','-s',fields[2]],cache,limit=32))
        if not 0<=size<=2_000_000:raise ValueError('Release file too large: '+name)
        value=auto_git(['cat-file','blob',fields[2]],cache)
        if len(value)!=size:raise ValueError('Git blob size mismatch')
        data[name]=value
    return data

def auto_fetch_main(state,ancestor):
    if not OID.fullmatch(ancestor):raise ValueError('Invalid trusted ancestor')
    if not Path('/usr/bin/gh').is_file():raise ValueError('Local GitHub CLI missing')
    cache=state/'auto-main.git'
    if cache.is_symlink():raise ValueError('Unsafe auto-main Git cache')
    if not cache.exists():auto_git(['init','--bare','--template=',str(cache)])
    if not cache.is_dir() or (cache/'config').is_symlink() or (cache/'objects').is_symlink():raise ValueError('Unsafe auto-main cache')
    if shutil.disk_usage(state).free<10*1024**3:raise ValueError('Auto-main disk reserve insufficient')
    auto_git(['fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head','--no-auto-gc','--',AUTO_URL,'+'+AUTO_REF+':'+AUTO_REF],cache)
    head=auto_git(['rev-parse','--verify',AUTO_REF],cache,limit=100).decode().strip()
    if not OID.fullmatch(head):raise ValueError('Invalid remote main OID')
    if auto_git(['merge-base','--is-ancestor',ancestor,head],cache,allow_failure=True) is None:raise ValueError('Remote main is not a descendant of trusted head; local review required')
    return head,auto_read_release(cache,head)

def auto_discover(state,now=time.time,fetch=None):
    """Policy-authorized local discovery; never accept remote tool supplied paths/code."""
    policy=auto_policy(state)
    if policy is None:return None
    status=auto_state(state)
    if now()-status.get('checked_at',0)<AUTO_INTERVAL:return None
    previous=status.get('observed_head',policy['anchor_commit'])
    status.update(checked_at=now(),repository=AUTO_REPO,ref=AUTO_REF)
    try:
        head,data=(fetch or auto_fetch_main)(state,previous)
        if not OID.fullmatch(head):raise ValueError('Invalid remote main commit')
        manifest=manifest_for(data);rid=manifest['id']
        status.update(observed_head=head,release_id=rid)
        if any(manifest['files'][name]!=expected for name,expected in policy['pinned_files'].items()):
            status.update(status='blocked',reason='Pinned supervisor/installer/startup/dependency file changed; local policy review required')
        else:
            existing=state/'deploy-queue'/(rid+'.json')
            if existing.exists() or existing.is_symlink():
                request=record(existing)
                status.update(status=request.get('status','unknown'),reason='Exact release already processed or queued')
            else:
                # Only the policy-selected commit's exact blob bytes can enter
                # the existing immutable release queue.
                with tempfile.TemporaryDirectory(prefix='trusted-main-',dir=state) as tmp:
                    stage=Path(tmp)
                    (stage/'dashboard_static').mkdir(mode=0o700)
                    for name,content in data.items():(stage/name).write_bytes(content)
                    approve_release(state,stage,rid)
                request=enqueue_local(state,rid)
                status.update(status=request['status'],reason='Exact trusted-main release queued')
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,KeyError,TypeError) as exc:
        status.update(status='blocked',reason=str(exc)[:300])
    atomic_json(state/'auto-main-status.json',status)
    return status

def enable_auto_main(expected_commit,expected_release):
    """One explicit local bootstrap; verify local and GitHub bytes before trusting main."""
    if not OID.fullmatch(expected_commit) or not HEX.fullmatch(expected_release):raise ValueError('Exact reviewed commit and release SHA256 required')
    if manifest_for(release_bytes(SOURCE))['id']!=expected_release:raise ValueError('Local release differs from reviewed manifest')
    if not services_ready():raise ValueError('Harness services must be active')
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    # This is a local operator action, not callable from MCP.
    timer='wsl-dev-harness-deployment.timer';service='wsl-dev-harness-deployment.service'
    subprocess.run(['/usr/bin/systemctl','--user','stop',timer],check=True,timeout=30)
    try:
        if subprocess.run(['/usr/bin/systemctl','--user','is-active','--quiet',service],timeout=15).returncode==0:raise ValueError('Deployment supervisor busy; retry when idle')
        lock=STATE/'supervisor.lock'
        if lock.is_symlink():raise ValueError('Unsafe supervisor lock')
        with lock.open('a') as guard:
            fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if (STATE/'deployment-drain.json').exists():raise ValueError('Deployment is already draining')
            head,data=auto_fetch_main(STATE,expected_commit)
            manifest=manifest_for(data)
            if head!=expected_commit or manifest['id']!=expected_release:raise ValueError('GitHub main differs from exact reviewed release')
            SUPERVISOR.mkdir(mode=0o700,parents=True,exist_ok=True)
            if SUPERVISOR.is_symlink():raise ValueError('Unsafe supervisor directory')
            dest=SUPERVISOR/'supervisor.py'
            previous=bytes_for(dest)
            backup=SUPERVISOR/('supervisor.previous-'+sha(previous)+'.py')
            if not backup.exists():
                with backup.open('xb') as out:out.write(previous)
                backup.chmod(0o400)
            elif bytes_for(backup)!=previous:raise ValueError('Supervisor backup mismatch')
            fd,tmp=tempfile.mkstemp(prefix='.supervisor-',dir=SUPERVISOR)
            try:
                with os.fdopen(fd,'wb') as out:
                    out.write(data['deployment-supervisor.py']);out.flush();os.fsync(out.fileno())
                os.chmod(tmp,0o500);os.replace(tmp,dest)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
            policy={'enabled':True,'repository':AUTO_REPO,'ref':AUTO_REF,'anchor_commit':head,'anchor_release':expected_release,
                    'pinned_files':{name:manifest['files'][name] for name in AUTO_PINNED}}
            # Local and remote release bytes are identical. Future normal code
            # releases are authorized by this explicit local trust policy.
            atomic_json(STATE/'auto-main-status.json',{'observed_head':head,'checked_at':0,'status':'enabled'})
            atomic_json(STATE/'auto-main-policy.json',policy)
            print('Trusted-main automatic deployment enabled for '+AUTO_REPO+' main.',flush=True)
    finally:
        subprocess.run(['/usr/bin/systemctl','--user','enable','--now',timer],check=True,timeout=30)

def disable_auto_main(state):
    p=state/'auto-main-policy.json'
    if p.exists():
        v=record(p);v['enabled']=False;atomic_json(p,v)
    print('Trusted-main auto-discovery disabled. Already approved queue entries are unchanged.')


async def local_info():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with asyncio.timeout(12):
        async with streamablehttp_client('http://127.0.0.1:8769/mcp') as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                async def call(name,args):
                    result=await session.call_tool(name,args)
                    if result.isError:raise RuntimeError(name+' failed')
                    value=result.structuredContent or json.loads(result.content[0].text)
                    if isinstance(value,dict) and set(value)=={'result'}:value=value['result']
                    return value
                live=await call('server_info',{})
                catalog=sorted((t.model_dump(mode='json',by_alias=True,exclude_none=True) for t in (await session.list_tools()).tools),key=lambda t:t['name'])
                live['tool_catalog_sha256']=sha(json.dumps(catalog,sort_keys=True,separators=(',',':')).encode())
                live['tool_count']=len(catalog)
                jobs=await call('list_jobs',{'limit':1})
                # Legacy 0.11.1 supports these capabilities; the newer server
                # also exposes a single lock-consistent activity snapshot.
                if live.get('deployment_activity'):
                    jobs.update(await call('invoke_capability',{'name':'deployment.activity','arguments':{}}))
                else:
                    runtime=await call('invoke_capability',{'name':'model.runtime','arguments':{}})
                    jobs['active_agents']=runtime.get('active_agents',0)
                    jobs['model_maintenance']=runtime.get('maintenance',False)
                    workflows=0
                    for p in (STATE/'workflows').glob('*.json'):
                        try:workflows+=record(p).get('status')=='running'
                        except (OSError,ValueError):raise ValueError('Cannot verify workflow inactivity')
                    jobs['active_workflows']=workflows
                return live,jobs


def services_ready():
    return all(subprocess.run(['/usr/bin/systemctl','--user','is-active','--quiet',name],
                              timeout=15).returncode==0
               for name in ('wsl-dev-harness.service','wsl-dev-harness-tunnel.service'))


def run_deploy(path,log):
    # No arguments or executables from queue records; run only approved immutable bytes.
    env={'HOME':str(HOME),'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8'}
    for name in ('XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS'):
        if name in os.environ:env[name]=os.environ[name]
    # Tests/upgrade may create files. Execute a private copy, not the approved archive.
    data=release_bytes(path)
    if manifest_for(data)!=record(path/'manifest.json') or manifest_for(data)['id']!=path.name:
        raise ValueError('Release changed before staging')
    with tempfile.TemporaryDirectory(prefix='harness-deployment-') as temp:
        stage=Path(temp)
        (stage/'dashboard_static').mkdir(mode=0o700)
        for name,content in data.items():
            (stage/name).write_bytes(content)
        with log.open('xb') as out:
            out.write(b'PREFLIGHT: temporary-server integration test\n');out.flush()
            result=subprocess.run([str(INSTALL/'.venv/bin/python'),str(stage/'smoke-universal.py')],
                                  cwd=stage,env=env,stdin=subprocess.DEVNULL,stdout=out,
                                  stderr=subprocess.STDOUT,timeout=300)
            if result.returncode:
                out.write(b'PREFLIGHT_FAILED: live service was not changed\n');out.flush()
                return result.returncode
            out.write(b'PREFLIGHT_PASS: deploying approved release\n');out.flush()
            result=subprocess.run(['/bin/bash',str(stage/'deploy.sh')],cwd=stage,env=env,
                                  stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT)
    return result.returncode


def process(state=STATE,info=None,ready=services_ready,runner=run_deploy,now=time.time):
    """One timer tick. Never replay an interrupted deployment."""
    info=info or (lambda:asyncio.run(local_info()))
    queue=state/'deploy-queue';queue.mkdir(mode=0o700,parents=True,exist_ok=True)
    if queue.is_symlink():raise ValueError('Unsafe queue')
    drain=state/'deployment-drain.json'
    lock=state/'supervisor.lock'
    if lock.is_symlink():raise ValueError('Unsafe supervisor lock')
    with lock.open('a') as guard:
        try:fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return None
        pending=[]
        for path in sorted(queue.glob('*.json'))[:256]:
            if not HEX.fullmatch(path.stem):continue
            try:item=record(path)
            except (OSError,ValueError):continue
            if item.get('id')!=path.stem:continue
            if item.get('status')=='running':
                item.update(status='interrupted',reason='Supervisor stopped during deployment; local recovery required',finished_at=now())
                atomic_json(path,item)
                return item
            if item.get('status') in ('queued','waiting_for_idle'):pending.append((path,item))
        if not pending:
            if drain.exists() or drain.is_symlink():return None
            discovered=auto_discover(state,now)
            if discovered is None or discovered.get('status')!='queued':return discovered
            path=queue/(discovered['release_id']+'.json')
            pending=[(path,record(path))]
        path,item=min(pending,key=lambda x:x[1].get('created_at',0))
        # Never interrupt active agents/workflows for a routine auto-deploy.
        # Wait without the drain marker so their dependent jobs can finish.
        if not drain.exists() and auto_policy(state) is not None:
            _,activity=info()
            if activity.get('active_agents',0) or activity.get('active_workflows',0) or activity.get('model_maintenance',False):
                item.update(status='waiting_for_idle',reason='Agent/workflow/model activity still running')
                atomic_json(path,item)
                return item
        rid=item['id']
        # Interlock with the server's job admission, across processes.
        gate=state/'deployment-admission.lock'
        if gate.is_symlink():raise ValueError('Unsafe admission lock')
        with gate.open('a') as admission:
            fcntl.flock(admission,fcntl.LOCK_EX)
            if drain.exists() or drain.is_symlink():
                marker=record(drain)
                if marker.get('id')!=rid:return None
            else:
                atomic_json(drain,{'id':rid,'created_at':now()})
        # A crash after stopping services leaves the drain in place until local recovery.
        terminal=False
        try:
            approved,_=verify_release(state,rid)
            if now()-item['created_at']>3600:
                item.update(status='failed',reason='Deployment expired waiting for idle',finished_at=now());terminal=True
            elif not ready():
                item.update(status='failed',reason='Required user services not active',finished_at=now());terminal=True
            else:
                live,jobs=info()
                if not live.get('deployment_drain') and item.get('local_bootstrap') is not True:
                    item.update(status='failed',reason='Running server lacks drain support; local bootstrap required',finished_at=now());terminal=True
                elif jobs.get('active_agents',0) or jobs.get('active_workflows',0) or jobs.get('model_maintenance',False):
                    item.update(status='waiting_for_idle',reason='Agent/workflow/model activity still running')
                    terminal=True # remove drain so dependent jobs can finish
                elif jobs.get('active_jobs')!=0:
                    item.update(status='waiting_for_idle')
                else:
                    # Old server cannot gate submissions: only an explicitly local bootstrap may proceed.
                    item.update(status='running',started_at=now())
                    atomic_json(path,item)
                    logs=state/'deploy-logs';logs.mkdir(mode=0o700,parents=True,exist_ok=True)
                    if logs.is_symlink():raise ValueError('Unsafe log directory')
                    code=runner(approved,logs/(rid+'.log'))
                    item.update(status='succeeded' if code==0 else 'failed',exit_code=code,finished_at=now())
                    if code!=0:
                        item['reason']='Deployment failed; inspect rollback result in log'
                        # Only release admission if prior deployment script restored a healthy service.
                        logpath=logs/(rid+'.log')
                        with logpath.open('rb') as out:
                            out.seek(max(0,logpath.stat().st_size-64000));tail=out.read(64000)
                        terminal=ready() and (b'ROLLBACK_OK:' in tail or b'PREFLIGHT_FAILED:' in tail or b'ROLLBACK_OK\n' in tail)
                        if terminal:
                            try:info()
                            except Exception:terminal=False
                    else:
                        if not ready():raise RuntimeError('Deployment returned success but user services are not active')
                        after,_=info()
                        before_digest=live.get('tool_catalog_sha256')
                        after_digest=after.get('tool_catalog_sha256')
                        item.update(installed_version=after.get('version'),tool_count=after.get('tool_count'),
                                    previous_tool_catalog_sha256=before_digest,tool_catalog_sha256=after_digest,
                                    client_schema_refresh_required=(before_digest!=after_digest) if before_digest and after_digest else None)
                        terminal=True
            atomic_json(path,item)
            return item
        except Exception as exc:
            # If execution had begun, do not claim rollback or automatically replay.
            began='started_at' in item
            item.update(status='interrupted' if began else 'failed',reason=str(exc)[:500],finished_at=now())
            atomic_json(path,item);terminal=not began
            return item
        finally:
            if terminal:
                with gate.open('a') as admission:
                    fcntl.flock(admission,fcntl.LOCK_EX)
                    if drain.exists() and record(drain).get('id')==rid:drain.unlink()


def install():
    """Explicit local bootstrap. Supervisor code lives outside the editable workspace."""
    SUPERVISOR.mkdir(mode=0o700,parents=True,exist_ok=True)
    if SUPERVISOR.is_symlink():raise ValueError('Unsafe supervisor installation')
    dest=SUPERVISOR/'supervisor.py';data=bytes_for(Path(__file__).resolve())
    if dest.exists():
        if bytes_for(dest)!=data:raise ValueError('Supervisor version differs; review and update locally')
    else:
        with dest.open('xb') as out:out.write(data)
        dest.chmod(0o500)
    units=HOME/'.config/systemd/user';units.mkdir(parents=True,exist_ok=True)
    service="""[Unit]
Description=Approved WSL Harness deployment supervisor
[Service]
Type=oneshot
ExecStart=%h/.local/share/wsl-dev-harness/.venv/bin/python %h/.local/share/wsl-dev-harness-supervisor/supervisor.py --process
UMask=0077
TimeoutStartSec=3600
"""
    timer="""[Unit]
Description=Process approved WSL Harness deployments
[Timer]
OnBootSec=20s
OnUnitInactiveSec=15s
Unit=wsl-dev-harness-deployment.service
[Install]
WantedBy=timers.target
"""
    for name,content in [('wsl-dev-harness-deployment.service',service),('wsl-dev-harness-deployment.timer',timer)]:
        path=units/name
        if path.is_symlink():raise ValueError('Unsafe unit path')
        if path.exists():
            if path.read_text()!=content:raise ValueError('Existing unit differs: '+name)
        else:
            with path.open('x') as out:out.write(content)
    subprocess.run(['/usr/bin/systemctl','--user','daemon-reload'],check=True)
    subprocess.run(['/usr/bin/systemctl','--user','enable','--now','wsl-dev-harness-deployment.timer'],check=True)
    print('Deployment supervisor installed and enabled; no release implicitly approved.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--plan',action='store_true')
    g.add_argument('--install',action='store_true')
    g.add_argument('--approve-and-enqueue',metavar='REVIEWED_SHA256')
    g.add_argument('--approve-only',metavar='REVIEWED_SHA256',help='Approve exact reviewed release without queueing it')
    g.add_argument('--process',action='store_true')
    g.add_argument('--enable-auto-main',nargs=2,metavar=('REVIEWED_COMMIT','REVIEWED_RELEASE'),help='One-time local grant for exact trusted GitHub main and pinned deploy authority')
    g.add_argument('--disable-auto-main',action='store_true')
    g.add_argument('--auto-main-status',action='store_true')
    g.add_argument('--status',metavar='RELEASE_SHA256')
    p.add_argument('--bootstrap-idle-confirmed',action='store_true',help='Local first deployment only: do not submit work while upgrading legacy server')
    a=p.parse_args()
    if a.bootstrap_idle_confirmed and not a.approve_and_enqueue:p.error('Bootstrap flag requires explicit release approval')
    try:
        if a.plan:print(json.dumps(manifest_for(release_bytes(SOURCE)),indent=2));return 0
        if a.install:install();return 0
        if a.enable_auto_main:enable_auto_main(*a.enable_auto_main);return 0
        if a.disable_auto_main:disable_auto_main(STATE);return 0
        if a.auto_main_status:print(json.dumps({'enabled':auto_policy(STATE) is not None,'status':auto_state(STATE)},indent=2));return 0
        if a.approve_only:
            print(json.dumps(approve_release(STATE,SOURCE,a.approve_only),indent=2));return 0
        if a.approve_and_enqueue:
            approve_release(STATE,SOURCE,a.approve_and_enqueue)
            print(json.dumps(enqueue_local(STATE,a.approve_and_enqueue,a.bootstrap_idle_confirmed),indent=2))
            return 0
        if a.process:
            result=process()
            if result:print(json.dumps(result))
            return 0
        if not HEX.fullmatch(a.status):raise ValueError('Invalid release ID')
        print(json.dumps(record(STATE/'deploy-queue'/(a.status+'.json')),indent=2));return 0
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        print('FAIL: '+str(exc),file=sys.stderr);return 1


if __name__=='__main__':sys.exit(main())
