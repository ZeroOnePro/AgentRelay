#!/usr/bin/env python3
"""Explicit local operator setup; no host actions are exposed as MCP tools."""
import argparse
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
import zipfile

BASE=Path(__file__).resolve().parent
HOME=Path.home()
CONF=HOME/'.config/wsl-dev-harness/config.json'
STATE=HOME/'.local/state/wsl-dev-harness'
INSTALL=HOME/'.local/share/wsl-dev-harness'
# Fixed Ubuntu repository packages, never an arbitrary remote package name.
SYSTEM_PACKAGES=('nodejs','npm','lua5.1','python3-venv','python3-pip')
DENY={'.git','.ssh','.aws','.gnupg','.npmrc','.netrc','.env','.venv','node_modules','__pycache__','.gradle','.idea'}
SECRET_SUFFIX={'.pem','.key','.p12','.pfx','.jks','.keystore'}
SAFE_ENV={'PATH':'/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8'}


def atomic_json(path,data):
    if path.is_symlink(): raise ValueError('Refusing symlink configuration')
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.local-preflight-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(data,f,indent=2);f.write('\n');f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def allowed_name(name):
    n=name.lower()
    return n not in DENY and not n.startswith('.env') and Path(n).suffix not in SECRET_SUFFIX and not any(v in n for v in ('credentials','id_rsa','id_ed25519','secrets','service-account'))


def regular_input(path):
    p=Path(path).expanduser()
    if not p.is_absolute() or any(x=='..' or not allowed_name(x) for x in p.parts[1:]):
        raise ValueError('Input must be an absolute path without restricted components')
    for part in (p,*p.parents):
        if part.is_symlink():raise ValueError('Symlink input or parent is not permitted')
    st=p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
        raise ValueError('Input must be a single regular file')
    return p


def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def register_input(config,project,label,path,expected):
    p=regular_input(path)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}',label) or not allowed_name(label):
        raise ValueError('Invalid input label')
    if sha(p)!=expected:raise ValueError('Approved input hash does not match')
    c=json.loads(config.read_text())
    if project not in c.get('projects',{}):raise ValueError('Project not allowlisted')
    inputs=c['projects'][project].setdefault('inputs',{})
    if label in inputs and inputs[label]!=str(p):raise ValueError('Existing label points to another file; use a new label')
    inputs[label]=str(p)
    c['projects'][project].setdefault('input_hashes',{})[label]=expected
    atomic_json(config,c)
    return p


def approve_java_source(config,project,relative,expected):
    # Exact reviewed source only; no access to other denied files is granted.
    import server
    if not server.reviewed_java_path(relative):
        raise ValueError('Not an eligible credential-named Java source path')
    c=json.loads(config.read_text())
    if project not in c.get('projects',{}):raise ValueError('Project not allowlisted')
    root=Path(c['workspace']).expanduser()/project
    p=root/relative
    if any(part.is_symlink() for part in (p,*p.parents)):
        raise ValueError('Symlinks not permitted')
    st=p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>server.MAX_FILE:
        raise ValueError('Expected a small regular Java source')
    data=p.read_bytes()
    if b'\0' in data or server.digest(data)!=expected:raise ValueError('Reviewed source hash mismatch')
    data.decode('utf-8')
    c['projects'][project].setdefault('reviewed_java_sources',{})[relative]=expected
    atomic_json(config,c)
    return p


def locked_requirements(text):
    """Only pinned PyPI package names and SHA256 wheel hashes; no URLs/options/includes."""
    clean=[]
    pattern=re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9.+!_-]*(?:\s+--hash=sha256:[a-fA-F0-9]{64})+')
    for line in text.splitlines():
        line=line.strip()
        if not line or line.startswith('#'):continue
        if not pattern.fullmatch(line):raise ValueError('Each requirement must be name==version followed by SHA256 hashes, on one line')
        clean.append(line)
    if not clean or len(clean)>500:raise ValueError('Select 1–500 pinned requirements')
    return '\n'.join(clean)+'\n'


def prepare_wheelhouse(lock,output):
    """Local network fetch, explicit CLI consent; only wheels, no project code execution."""
    lock=regular_input(lock)
    output=Path(output).expanduser().absolute()
    if output.suffix!='.zip' or output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('Choose a new .zip output in an existing directory')
    normalized=locked_requirements(lock.read_text())
    with tempfile.TemporaryDirectory(prefix='harness-wheelhouse-') as tmp:
        folder=Path(tmp); req=folder/'requirements.lock';req.write_text(normalized)
        wheels=folder/'wheels';wheels.mkdir()
        env=dict(SAFE_ENV,HOME=tmp,PIP_CONFIG_FILE=os.devnull)
        cmd=['/usr/bin/python3','-m','pip','--isolated','download','--disable-pip-version-check','--no-input',
             '--index-url','https://pypi.org/simple','--require-hashes','--only-binary=:all:',
             '--dest',str(wheels),'-r',str(req)]
        print('Fetching reviewed hash-pinned wheels for system Python:',flush=True)
        subprocess.run(cmd,env=env,check=True,timeout=900)
        entries=sorted(wheels.iterdir())
        if not entries or any(p.suffix!='.whl' or p.is_symlink() or not p.is_file() for p in entries):
            raise ValueError('Unexpected wheelhouse download')
        if sum(p.stat().st_size for p in entries)>1_000_000_000:raise ValueError('Wheelhouse exceeds 1 GB')
        # Exclusive creation prevents overwrite, including a concurrent destination.
        with output.open('xb') as stream:
            with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED) as z:
                z.write(req,'requirements.lock')
                for wheel in entries:z.write(wheel,'wheels/'+wheel.name)
    print('Wheelhouse:',output)
    print('SHA256:',sha(output))
    return output


def run_status(argv,timeout=15):
    try:
        r=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=timeout)
        return r.returncode,r.stdout.strip()[:4000]
    except (OSError,subprocess.TimeoutExpired) as e:return 1,str(e)


def host_check():
    rc=0
    for service in ('wsl-dev-harness.service','wsl-dev-harness-tunnel.service'):
        for operation in ('is-enabled','is-active'):
            code,msg=run_status(['systemctl','--user',operation,service])
            print(service,operation,code,msg);rc|=int(code!=0)
    code,msg=run_status([str(INSTALL/'.venv/bin/python'),str(INSTALL/'probe.py')],timeout=20)
    print('MCP probe:',msg);rc|=int(code!=0)
    health=HOME/'.local/share/openai-tunnel/health.url'
    url=health.read_text().strip() if health.is_file() and not health.is_symlink() else ''
    if re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}',url):
        code,msg=run_status(['curl','-fsS','--max-time','5',url+'/readyz'])
        print('Tunnel readiness:',msg);rc|=int(code!=0)
    else:
        print('Tunnel readiness URL unavailable');rc=1
    for executable in ('python3','node','npm','lua5.1','docker'):
        found=shutil.which(executable,path=SAFE_ENV['PATH'])
        print('System tool',executable,found or 'MISSING')
    return rc


def windows_boot_evidence():
    # Read-only, exact Windows task name. Never start a process/task or disclose task arguments.
    exe='/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
    if not Path(exe).is_file():return None
    code=r"""$ErrorActionPreference='Stop'; $os=Get-CimInstance Win32_OperatingSystem; $t=Get-ScheduledTask -TaskName 'WSL-Dev-Harness-AutoStart'; $i=Get-ScheduledTaskInfo -TaskName 'WSL-Dev-Harness-AutoStart'; [pscustomobject]@{boot=$os.LastBootUpTime.ToUniversalTime().ToString('o'); task_state=[string]$t.State; last_run=$i.LastRunTime.ToUniversalTime().ToString('o')} | ConvertTo-Json -Compress"""
    rc,out=run_status([exe,'-NoProfile','-NonInteractive','-Command',code],timeout=30)
    if rc:
        print('Windows boot/task evidence unavailable.')
        return None
    try:
        value=json.loads(out)
        if not isinstance(value,dict) or not all(isinstance(value.get(k),str) for k in ('boot','task_state','last_run')):
            return None
        return {k:value[k] for k in ('boot','task_state','last_run')}
    except ValueError:return None


def boot_check(record,mode,boot_id=None,check=host_check,windows=None):
    current=boot_id or Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    if not re.fullmatch(r'[a-f0-9-]{36}',current):raise ValueError('Invalid boot ID')
    status=check()
    if mode=='record':
        if status:return 1
        atomic_json(record,{'boot_id':current,'windows':windows})
        print('Baseline recorded; no reboot performed.')
        return 0
    if not record.is_file() or record.is_symlink():raise ValueError('No boot baseline; run --boot-record first')
    previous=json.loads(record.read_text())
    baseline=previous['boot_id']
    if baseline==current:
        print('NOT VERIFIED: same WSL kernel boot ID.')
        return 1
    if status:
        print('FAIL: new WSL boot observed but services are not ready.')
        return 1
    print('PASS: changed WSL kernel boot ID and local MCP/tunnel ready.')
    old_windows=previous.get('windows')
    if old_windows and windows:
        if old_windows['boot']==windows['boot']:
            print('Windows boot unchanged; only WSL restart verified.')
        else:
            print('PASS: Windows boot timestamp changed.')
            print('Windows scheduled task state:',windows['task_state'],'last run:',windows['last_run'])
    else:print('Windows boot evidence unavailable; only WSL restart verified.')
    print('Remote ChatGPT discovery must be checked separately.')
    return 0


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check',action='store_true')
    g.add_argument('--install-system',action='store_true',help='Explicitly install fixed Ubuntu APT toolchain packages (sudo)')
    g.add_argument('--register-input',nargs=4,metavar=('PROJECT','LABEL','FILE','SHA256'))
    g.add_argument('--approve-java-source',nargs=3,metavar=('PROJECT','REVIEWED_PATH','SHA256'),help='Explicit local approval of exact reviewed Java source bytes for offline snapshots only')
    g.add_argument('--wheelhouse',nargs=2,metavar=('LOCK','NEW_ZIP'))
    g.add_argument('--boot-record',action='store_true')
    g.add_argument('--boot-verify',action='store_true')
    a=p.parse_args()
    try:
        if a.check:return host_check()
        if a.install_system:
            osinfo=Path('/etc/os-release').read_text()
            if not re.search(r'^ID="?ubuntu"?$',osinfo,re.M):raise ValueError('Ubuntu only')
            subprocess.run(['sudo','apt-get','update'],check=True)
            subprocess.run(['sudo','apt-get','install','-y',*SYSTEM_PACKAGES],check=True)
            print('System toolchain packages installed; existing user runtimes untouched.')
            return 0
        if a.register_input:
            path=register_input(CONF,*a.register_input)
            print('Registered read-only input:',path)
            print('Deploy/restart after active jobs finish to load updated configuration.')
            return 0
        if a.approve_java_source:
            path=approve_java_source(CONF,*a.approve_java_source)
            print('Approved exact reviewed Java source for sandbox snapshots:',path)
            print('Deploy/restart after active jobs finish; changed bytes require fresh local review.')
            return 0
        if a.wheelhouse:prepare_wheelhouse(*a.wheelhouse);return 0
        return boot_check(STATE/'boot-verification.json','record' if a.boot_record else 'verify',windows=windows_boot_evidence())
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        print('FAIL:',exc,file=sys.stderr);return 1


if __name__=='__main__':sys.exit(main())
