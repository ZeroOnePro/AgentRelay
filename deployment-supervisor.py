#!/usr/bin/env python3
"""Local-only deployment supervisor; deploys exact operator-approved release bytes."""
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
FILES=('server.py','probe.py','test_server.py','configure.py','requirements.txt',
       'start-server.sh','start-tunnel.sh','deploy.sh','upgrade.sh','test_deploy.py',
       'test_probe.py','test_verify_local_ops.py','test_local_preflight.py','test_universal.py',
       'test_deployment_supervisor.py','verify-local-ops.py','local-docker-build.py',
       'local-preflight.py','smoke-mcp.py','smoke-universal.py','deployment-supervisor.py')
RUNTIME=FILES[:7]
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
    if set(p.name for p in path.iterdir())!=set(FILES)|{'manifest.json'}:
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
                return live,await call('list_jobs',{'limit':1})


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
        if not pending:return None
        path,item=min(pending,key=lambda x:x[1].get('created_at',0))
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
    g.add_argument('--status',metavar='RELEASE_SHA256')
    p.add_argument('--bootstrap-idle-confirmed',action='store_true',help='Local first deployment only: do not submit work while upgrading legacy server')
    a=p.parse_args()
    if a.bootstrap_idle_confirmed and not a.approve_and_enqueue:p.error('Bootstrap flag requires explicit release approval')
    try:
        if a.plan:print(json.dumps(manifest_for(release_bytes(SOURCE)),indent=2));return 0
        if a.install:install();return 0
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
