"""Local MCP development harness; no tunnel credentials are required by this process."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid

CONFIG_PATH = Path(os.environ.get('DEV_HARNESS_CONFIG', str(Path.home() / '.config/wsl-dev-harness/config.json')))
CONFIG = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.is_file() else {}
ROOT = Path(os.environ.get('DEV_HARNESS_WORKSPACE', str(Path(CONFIG.get('workspace', '~/workspace')).expanduser()))).resolve()
STATE = Path(os.environ.get('DEV_HARNESS_STATE', str(Path.home() / '.local/state/wsl-dev-harness'))).resolve()
PROJECT_CONFIG = CONFIG.get('projects', {})
PROJECTS = tuple(p for p in os.environ.get('DEV_HARNESS_PROJECTS', ','.join(PROJECT_CONFIG)).split(',') if p)
if not isinstance(PROJECT_CONFIG, dict): raise ValueError('projects must be an object')
DENY = {'.git', '.ssh', '.aws', '.gnupg', '.npmrc', '.netrc', '.env', '.venv', 'node_modules', '__pycache__', '.gradle', '.idea'}
SECRET_SUFFIX = {'.pem', '.key', '.p12', '.pfx', '.jks', '.keystore'}
MAX_FILE = 1_000_000
MAX_LOG = 2_000_000
MAX_SNAPSHOT = 2_000_000_000
MAX_ENTRIES = 60_000
MAX_ARTIFACT = 2_000_000_000
ARTIFACT_SUFFIXES = {'.ipa', '.apk', '.aab', '.jar', '.zip', '.tar', '.gz', '.json', '.txt', '.log', '.xml', '.html'}
JOBS = {}
LOCK = threading.RLock()
CANCEL = {}

def worker_capacity():
    cpu = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    available = 0
    try:
        available = int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:'))) // 1024
    except (OSError, StopIteration, ValueError):
        pass
    cpu_cap = max(1, cpu - max(0, int(CONFIG.get('reserve_cpu', 2))))
    mem_cap = max(1, (available - max(1024, int(CONFIG.get('reserve_memory_mib', 2048)))) // max(512, int(CONFIG.get('memory_per_worker_mib', 1536))))
    # Account for snapshot space and leave 10 GiB free.
    disk_cap = max(1, (shutil.disk_usage(ROOT if ROOT.exists() else Path.home()).free - 10 * 1024**3) // MAX_SNAPSHOT)
    return min(cpu_cap, mem_cap, disk_cap, max(1, min(32, int(CONFIG.get('worker_limit', 12)))))

WORKERS = worker_capacity()
POOL = concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS)
ENV = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/tmp', 'LANG': 'C.UTF-8', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}


def allowed(name):
    n = name.lower()
    return n not in DENY and not n.startswith('.env') and Path(n).suffix not in SECRET_SUFFIX and not any(s in n for s in ('credentials', 'id_rsa', 'id_ed25519', 'secrets', 'service-account'))


def project_root(project):
    if project not in PROJECTS or Path(project).name != project:
        raise ValueError('Project not allowlisted')
    p = ROOT / project
    if p.is_symlink() or not p.is_dir() or p.resolve().parent != ROOT:
        raise ValueError('Project unavailable or symlinked')
    return p


def path_for(project, relative, *, missing=False):
    base = project_root(project)
    rel = Path(relative)
    if rel.is_absolute() or '..' in rel.parts or any(not allowed(part) for part in rel.parts):
        raise ValueError('Path not permitted')
    current = base
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symlinks not permitted')
    if not current.resolve().is_relative_to(base):
        raise ValueError('Outside project')
    if not missing and not current.exists():
        raise ValueError('Path not found')
    return current


def audit(action, **fields):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK, (STATE / 'audit.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps({'ts': time.time(), 'action': action, **fields}, ensure_ascii=False) + '\n')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def server_info():
    """Return actual local harness capabilities and sandbox availability."""
    return {'name': 'wsl-dev-harness', 'version': '0.2.1', 'projects': list(PROJECTS), 'max_parallel_jobs': WORKERS, 'queue_limit': WORKERS * 4, 'sandbox_binary_present': bool(shutil.which('bwrap')), 'artifact_export_configured': bool(CONFIG.get('export_directory')), 'job_mode': 'isolated disposable snapshot; no network; no host shell'}


def list_projects():
    """List allowlisted projects that currently exist in WSL."""
    return [p for p in PROJECTS if (ROOT / p).is_dir() and not (ROOT / p).is_symlink()]


def list_files(project: str, directory: str = '.', limit: int = 200):
    """List relative files and directories, skipping secrets, symlinks and dependency caches."""
    base = project_root(project)
    p = path_for(project, directory)
    if not p.is_dir():
        raise ValueError('Not a directory')
    cap = min(max(limit, 1), 1000)
    items = []
    for child in sorted(p.iterdir(), key=lambda x: x.name):
        if allowed(child.name) and not child.is_symlink() and (child.is_dir() or child.is_file()):
            items.append({'path': str(child.relative_to(base)), 'type': 'dir' if child.is_dir() else 'file'})
            if len(items) == cap:
                break
    return items


def read_file(project: str, path: str):
    """Read a small UTF-8 source file and return its SHA256 for guarded updates."""
    p = path_for(project, path)
    if not p.is_file() or p.stat().st_size > MAX_FILE or p.stat().st_nlink != 1:
        raise ValueError('Only small regular files with one hard link are permitted')
    with p.open('rb') as f:
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE or b'\0' in data:
        raise ValueError('File too large or binary')
    audit('read_file', project=project, path=path)
    return {'path': path, 'sha256': digest(data), 'text': data.decode('utf-8')}


def write_file(project: str, path: str, text: str, expected_sha256: str):
    """Write one UTF-8 source file. Requires SHA256 from read_file or NEW for creation. No delete."""
    p = path_for(project, path, missing=True)
    data = text.encode('utf-8')
    if len(data) > MAX_FILE or b'\0' in data or not p.parent.is_dir():
        raise ValueError('Invalid data or missing parent')
    with LOCK:
        if p.exists():
            old = read_file(project, path)
            if old['sha256'] != expected_sha256:
                raise ValueError('Conflict: SHA256 mismatch; read again')
            mode = stat.S_IMODE(p.stat().st_mode) & 0o777
            fd, name = tempfile.mkstemp(prefix='.devharness-', dir=p.parent)
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(data)
                os.chmod(name, mode)
                if read_file(project, path)['sha256'] != expected_sha256:
                    raise ValueError('Conflict before replace')
                os.replace(name, p)
            finally:
                if os.path.exists(name): os.unlink(name)
        else:
            if expected_sha256 != 'NEW':
                raise ValueError('Creation requires NEW')
            with p.open('xb') as f: f.write(data)
        audit('write_file', project=project, path=path, sha256=digest(data))
    return {'path': path, 'sha256': digest(data), 'bytes': len(data)}


def git_inspect(project: str, mode: str = 'status'):
    """Inspect Git status, diff or recent history; never commit or push."""
    variants = {'status': ['status', '--short', '--branch'], 'diff': ['diff', '--no-ext-diff', '--no-textconv'], 'staged': ['diff', '--cached', '--no-ext-diff', '--no-textconv'], 'log': ['log', '-10', '--oneline']}
    if mode not in variants: raise ValueError('Invalid Git mode')
    base = project_root(project)
    cmd = ['/usr/bin/git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '-C', str(base), *variants[mode]]
    with tempfile.TemporaryFile() as out:
        r = subprocess.run(cmd, env=ENV, stdout=out, stderr=subprocess.STDOUT, timeout=20)
        out.seek(0)
        data = out.read(MAX_FILE + 1)
    audit('git_inspect', project=project, mode=mode)
    return {'exit_code': r.returncode, 'output': data[:MAX_FILE].decode('utf-8', 'replace'), 'truncated': len(data)>MAX_FILE}


def snapshot(src, dst, exclude=(), cancel=None):
    # Explicit relative top-level excludes only; never silently ignore unreadable source files.
    excluded = set(exclude)
    if any(not isinstance(x, str) or Path(x).name != x or x in ('', '.', '..') for x in excluded):
        raise ValueError('snapshot exclusions must be top-level names')
    total = count = 0
    dst.mkdir(mode=0o700)
    for directory, dirs, files in os.walk(src, followlinks=False):
        if cancel is not None and cancel.is_set(): raise InterruptedError('cancelled')
        base = Path(directory)
        dirs[:] = [d for d in dirs if allowed(d) and not (base / d).is_symlink() and not (base == src and d in excluded)]
        target = dst / base.relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for filename in files:
            p = base / filename
            if not allowed(filename) or p.is_symlink() or (base == src and filename in excluded): continue
            info = p.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1: continue
            count += 1; total += info.st_size
            if total > MAX_SNAPSHOT or count > MAX_ENTRIES:
                raise ValueError('Snapshot size/entry limit exceeded')
            shutil.copy2(p, target / filename)


def job_worker(job, base, argv, timeout):
    jid = job['id']
    folder = STATE / 'jobs' / jid
    log = folder / 'output.log'
    try:
        with LOCK:
            if CANCEL[jid].is_set():
                job['status'] = 'cancelled'
                return
            job.update(status='running', started_at=time.time())
        folder.mkdir(mode=0o700, parents=True)
        work = folder / 'work'
        snapshot(base, work, PROJECT_CONFIG.get(job['project'], {}).get('snapshot_exclude', []), CANCEL[jid])
        if CANCEL[jid].is_set(): raise InterruptedError('cancelled')
        sandbox = shutil.which('bwrap')
        if not sandbox: raise RuntimeError('bubblewrap required; no unsafe fallback')
        cmd = [sandbox, '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL', '--ro-bind', '/usr', '/usr']
        for p in ('/bin','/sbin','/lib','/lib64'):
            if Path(p).exists(): cmd += ['--ro-bind', p, p]
        cmd += ['--proc','/proc','--dev','/dev','--tmpfs','/tmp','--dir','/home','--dir','/work','--bind',str(work),'/work','--dir','/inputs']
        # Explicit local-operator-approved regular files only. No directory or Docker socket mounts.
        for label, source in PROJECT_CONFIG.get(job['project'], {}).get('inputs', {}).items():
            src = Path(source).expanduser()
            if not valid_label(label) or not src.is_absolute() or src.is_symlink() or not src.is_file() or not allowed(src.name):
                raise ValueError('Invalid configured input file')
            if any(not allowed(part) for part in src.parts[1:]):
                raise ValueError('Configured input includes restricted path')
            cmd += ['--ro-bind', str(src.resolve()), '/inputs/' + label]
        cmd += ['--chdir','/work','--clearenv','--setenv','PATH','/usr/bin:/bin','--setenv','HOME','/tmp','--setenv','LANG','C.UTF-8','--',*argv]
        with log.open('wb') as out:
            proc = subprocess.Popen(cmd, env=ENV, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + timeout
            reason = None
            while proc.poll() is None:
                if CANCEL[jid].is_set(): reason='cancelled'
                elif time.monotonic() >= deadline: reason='timeout'
                elif log.stat().st_size > MAX_LOG: reason='log_limit'
                if reason:
                    os.killpg(proc.pid, signal.SIGKILL)
                    break
                time.sleep(0.2)
            rc = proc.wait()
        with LOCK: job.update(status=reason or ('succeeded' if rc == 0 else 'failed'), exit_code=rc)
    except Exception as exc:
        with LOCK: job.update(status='cancelled' if CANCEL[jid].is_set() else 'failed', error=str(exc))
    finally:
        with LOCK: job['finished_at'] = time.time()
        audit('job_finished', id=jid, status=job['status'])


def run_command(project: str, argv: list[str], timeout_seconds: int = 120):
    """Queue an argv command in a disposable copy of a project, with bubblewrap, no network and no host credentials. Changes never propagate to the original project."""
    base = project_root(project)
    if not shutil.which('bwrap'): raise ValueError('bubblewrap not installed; command execution disabled')
    if not argv or len(argv)>80 or any(not a or len(a)>8192 or '\0' in a for a in argv): raise ValueError('Invalid argv')
    if not 1 <= timeout_seconds <= 1800: raise ValueError('Timeout must be 1–1800 seconds')
    with LOCK:
        if sum(j['status'] in ('queued','running') for j in JOBS.values()) >= WORKERS * 4: raise ValueError('Queue full')
        jid = uuid.uuid4().hex
        job = {'id': jid, 'project':project, 'status':'queued', 'created_at':time.time()}
        JOBS[jid]=job
        CANCEL[jid]=threading.Event()
        audit('job_queued', id=jid, project=project, executable=Path(argv[0]).name)
        POOL.submit(job_worker, job, base, argv, timeout_seconds)
        return dict(job)


def get_job_status(job_id: str):
    """Return queued/running/terminal job status."""
    with LOCK:
        if job_id not in JOBS: raise ValueError('Unknown job in this server session')
        return dict(JOBS[job_id])


def get_job_logs(job_id: str, offset: int = 0, limit: int = 16000):
    """Read a bounded page of stdout/stderr from a job."""
    get_job_status(job_id)
    p = STATE / 'jobs' / job_id / 'output.log'
    if not p.exists(): return {'output':'','next_offset':0}
    with p.open('rb') as f:
        f.seek(max(offset,0)); b=f.read(min(max(limit,1),65536)); pos=f.tell()
    return {'output':b.decode('utf-8','replace'),'next_offset':pos}


def cancel_job(job_id: str):
    """Request cancellation of a queued or running sandbox job."""
    with LOCK:
        job = get_job_status(job_id)
        if job['status'] not in ('queued', 'running'):
            return job
        CANCEL[job_id].set()
        audit('cancel_job', id=job_id)
        return dict(job, cancellation_requested=True)


def delete_file(project: str, path: str, expected_sha256: str):
    """Delete a single regular text file only if the supplied SHA256 matches; no recursive delete."""
    with LOCK:
        info = read_file(project, path)
        if info['sha256'] != expected_sha256: raise ValueError('Conflict: SHA256 mismatch; read again')
        p = path_for(project, path)
        p.unlink()
        audit('delete_file', project=project, path=path, sha256=expected_sha256)
    return {'path': path, 'deleted': True}


def move_file(project: str, path: str, destination: str, expected_sha256: str):
    """Move a regular text file within its project without overwriting a destination."""
    with LOCK:
        info = read_file(project, path)
        if info['sha256'] != expected_sha256: raise ValueError('Conflict: SHA256 mismatch; read again')
        src = path_for(project, path)
        dst = path_for(project, destination, missing=True)
        if dst.exists() or not dst.parent.is_dir(): raise ValueError('Destination exists or parent missing')
        os.link(src, dst, follow_symlinks=False)
        try: src.unlink()
        except OSError:
            dst.unlink()
            raise
        audit('move_file', project=project, path=path, destination=destination, sha256=expected_sha256)
    return {'path': destination, 'sha256': expected_sha256}



def valid_label(name):
    return isinstance(name, str) and 0 < len(name) <= 160 and name not in ('.', '..') and all(c.isascii() and (c.isalnum() or c in '._-') for c in name) and allowed(name)


def artifact_path(job_id, relative):
    job = get_job_status(job_id)
    if job['status'] != 'succeeded':
        raise ValueError('Only successful jobs can export artifacts')
    base = STATE / 'jobs' / job_id / 'work'
    rel = Path(relative)
    if rel.is_absolute() or not rel.parts or '..' in rel.parts or any(not allowed(x) for x in rel.parts):
        raise ValueError('Invalid artifact path')
    p = base
    for part in rel.parts:
        p = p / part
        if p.is_symlink(): raise ValueError('Symlink not permitted')
    if not p.resolve().is_relative_to(base.resolve()) or not p.is_file() or p.suffix.lower() not in ARTIFACT_SUFFIXES:
        raise ValueError('Artifact not a permitted regular file')
    info = p.stat()
    if info.st_nlink != 1 or info.st_size > MAX_ARTIFACT:
        raise ValueError('Artifact size/link limit')
    return p


def inspect_artifact(job_id: str, path: str):
    """Hash a permitted output of a successful isolated job before exporting it."""
    p = artifact_path(job_id, path)
    with p.open('rb') as f: sha = hashlib.file_digest(f, 'sha256').hexdigest()
    return {'path': path, 'sha256': sha, 'bytes': p.stat().st_size}


def export_artifact(job_id: str, path: str, name: str, expected_sha256: str):
    """Export one successful job artifact to the locally configured dedicated directory. Never overwrite."""
    root = CONFIG.get('export_directory')
    if not root: raise ValueError('Artifact export not configured by local operator')
    dest = Path(root).expanduser()
    if not dest.is_absolute() or dest.is_symlink() or not dest.is_dir(): raise ValueError('Invalid export directory')
    if not valid_label(name) or Path(name).suffix.lower() not in ARTIFACT_SUFFIXES:
        raise ValueError('Invalid export filename')
    p = artifact_path(job_id, path)
    target = dest / name
    if target.exists() or target.is_symlink(): raise ValueError('Destination exists')
    h = hashlib.sha256(); size = 0
    with LOCK:
        # Reserve destination exclusively; remove only this newly-created file on failure.
        with target.open('xb') as out:
            try:
                with p.open('rb') as src:
                    while chunk := src.read(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_ARTIFACT: raise ValueError('Artifact size limit')
                        h.update(chunk); out.write(chunk)
                if h.hexdigest() != expected_sha256: raise ValueError('Artifact SHA256 mismatch')
            except BaseException:
                out.close(); target.unlink(missing_ok=True); raise
        audit('artifact_export', id=job_id, path=path, name=name, sha256=h.hexdigest())
    return {'name': name, 'sha256': h.hexdigest(), 'bytes': size}


if __name__ == '__main__':
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP('WSL Dev Harness', host='127.0.0.1', port=8769, stateless_http=True, json_response=True)
    for tool in (server_info,list_projects,list_files,read_file,write_file,git_inspect,run_command,get_job_status,get_job_logs,cancel_job,delete_file,move_file,inspect_artifact,export_artifact):
        mcp.tool()(tool)
    mcp.run(transport='streamable-http')
