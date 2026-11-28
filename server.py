"""Local MCP development harness; no tunnel credentials are required by this process."""
import concurrent.futures
import contextlib
import hashlib
import errno
import fcntl
import pty
import select
import struct
import termios
import json
import os
import re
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
ACTIVE_WEIGHT = 0
TERMINALS = {}
SCHEDULE = threading.Condition(LOCK)
TERMINAL = {'succeeded', 'failed', 'cancelled', 'timeout', 'log_limit', 'interrupted'}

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


# Dynamic entries are only created by this server in previously absent directories.
# Existing directories require explicit local configuration; never auto-discover the home.
DYNAMIC_PROJECTS={}


def valid_project_name(name):
    return isinstance(name,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) is not None and allowed(name)


def dynamic_record_path(name):
    if not valid_project_name(name):raise ValueError('Invalid project name')
    return STATE/'dynamic-projects'/(name+'.json')


def dynamic_identity(path):
    if path.is_symlink() or not path.is_dir() or path.resolve().parent!=ROOT:
        raise ValueError('Dynamic workspace unavailable or replaced')
    info=path.stat()
    return {'device':info.st_dev,'inode':info.st_ino}


def project_names():
    return tuple(dict.fromkeys([*PROJECTS,*DYNAMIC_PROJECTS]))


def recover_projects():
    directory=STATE/'dynamic-projects'
    if not directory.is_dir() or directory.is_symlink():return 0
    with LOCK:
        for entry in sorted(directory.glob('*.json'))[:256]:
            try:
                if entry.is_symlink() or not valid_project_name(entry.stem) or entry.stat().st_size>4096:continue
                record=json.loads(entry.read_text())
                if entry.stem in PROJECTS or record.get('name')!=entry.stem:continue
                if record.get('root')!=str(ROOT) or dynamic_identity(ROOT/entry.stem)!=record.get('identity'):continue
                DYNAMIC_PROJECTS[entry.stem]=record
            except (OSError,ValueError,AttributeError):continue
    return len(DYNAMIC_PROJECTS)


def project_root(project):
    if project not in project_names() or Path(project).name != project:
        raise ValueError('Project not allowlisted')
    p = ROOT / project
    if p.is_symlink() or not p.is_dir() or p.resolve().parent != ROOT:
        raise ValueError('Project unavailable or symlinked')
    if project in DYNAMIC_PROJECTS and dynamic_identity(p)!=DYNAMIC_PROJECTS[project]['identity']:
        raise ValueError('Dynamic project identity changed; local review required')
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


def valid_job_id(jid):
    return isinstance(jid,str) and re.fullmatch(r'[a-f0-9]{32}',jid) is not None


def persist_job(job):
    # Persist metadata only, never command arguments or credentials.
    if not valid_job_id(job['id']): raise ValueError('Invalid job ID')
    directory=STATE/'job-index'
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    data={k:job[k] for k in ('id','project','status','created_at','started_at','finished_at','exit_code','weight','parent_job','cwd','interactive') if k in job}
    if 'error' in job: data['error']=str(job['error'])[:1000]
    fd,tmp=tempfile.mkstemp(dir=directory,prefix='.job-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            json.dump(data,out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
        os.replace(tmp,directory/(job['id']+'.json'))
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def recover_jobs():
    directory=STATE/'job-index'
    if not directory.is_dir(): return 0
    recovered=0
    with LOCK:
        for path in sorted(directory.glob('*.json')):
            if path.is_symlink() or not valid_job_id(path.stem) or path.stat().st_size>16384: continue
            try: job=json.loads(path.read_text())
            except (OSError,ValueError): continue
            if not isinstance(job,dict) or job.get('id')!=path.stem or job.get('project') not in project_names(): continue
            if job.get('status') in ('queued','running'):
                job.update(status='interrupted',finished_at=time.time(),error='Server restarted; command was not automatically replayed')
                persist_job(job)
            if job.get('status') not in TERMINAL: continue
            JOBS[job['id']]=job
            recovered+=1
    return recovered


def server_info():
    """Return actual local harness capabilities and sandbox availability."""
    return {'name': 'wsl-dev-harness', 'version': '0.7.0', 'projects': list(project_names()), 'max_parallel_jobs': WORKERS, 'queue_limit': WORKERS * 4, 'sandbox_binary_present': bool(shutil.which('bwrap')), 'artifact_export_configured': bool(CONFIG.get('export_directory')), 'java_runtime_projects':[p for p in project_names() if PROJECT_CONFIG.get(p,{}).get('java_runtime',False)], 'job_mode': 'isolated disposable snapshot; no network; no host shell', 'persistent_job_index': True, 'interactive_sandbox_terminal': True, 'dynamic_admission': True, 'approved_input_hashes': True, 'reviewed_java_source_policy': 'local opt-in; exact hash; snapshot only', 'dynamic_projects': True, 'stack_detection': True, 'dependency_bundles': ['pip','npm'], 'persistent_tasks': True, 'isolated_web_check': True, 'deployment_drain': True, 'deployment_draining': (STATE/'deployment-drain.json').exists(), 'deployment_policy': 'exact locally approved release only', 'capability_contract': 1, 'durable_workflows': True, 'runtime_profiles': True, 'independent_model_agent': False}


def list_projects():
    """List allowlisted projects that currently exist in WSL."""
    result=[]
    for p in project_names():
        try:project_root(p)
        except (OSError,ValueError):continue
        result.append(p)
    return result


def create_project(name: str, description: str = ''):
    """Create a new empty managed Git workspace; never adopt or overwrite existing directories."""
    if not valid_project_name(name) or len(description)>1000 or '\0' in description:
        raise ValueError('Invalid project name or description')
    with LOCK:
        if not ROOT.is_dir() or ROOT.is_symlink():raise ValueError('Workspace root unavailable')
        if len(DYNAMIC_PROJECTS)>=64:raise ValueError('Dynamic workspace limit reached; local administration required')
        path=ROOT/name
        registry=dynamic_record_path(name)
        if name in project_names() or path.exists() or path.is_symlink() or registry.exists() or registry.is_symlink():
            raise ValueError('Project or directory already exists; use explicit local registration for existing work')
        path.mkdir(mode=0o700)
        identity=dynamic_identity(path)
        # Fixed Git commands and built-in files only. No project code, templates, hooks or remote URLs.
        env=dict(ENV,GIT_AUTHOR_NAME='WSL Dev Harness',GIT_AUTHOR_EMAIL='harness@localhost',
                 GIT_COMMITTER_NAME='WSL Dev Harness',GIT_COMMITTER_EMAIL='harness@localhost')
        def git(*args):
            return subprocess.run(['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','commit.gpgsign=false','-C',str(path),*args],
                                  env=env,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
        try:
            git('init','--initial-branch=main','--template=')
            (path/'README.md').write_text('# '+name+'\n\n'+description.strip()+'\n',encoding='utf-8')
            (path/'.gitignore').write_text('__pycache__/\n.venv/\nnode_modules/\nbuild/\ndist/\n.env*\n',encoding='utf-8')
            (path/'AGENTS.md').write_text('# Development workflow\n\nInspect manifests and tests; plan the complete requested outcome. Preserve user changes, test in isolated jobs, apply reviewed changes by hash, and report actual verification separately from unverified integration. Do not store credentials in source.\n',encoding='utf-8')
            git('add','--','README.md','.gitignore','AGENTS.md')
            git('commit','-m','Initialize managed workspace')
            head=git('rev-parse','HEAD').stdout.decode().strip()
            record={'name':name,'root':str(ROOT),'identity':identity,'created_at':time.time()}
            registry.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if registry.parent.is_symlink():raise ValueError('Registry directory is a symlink')
            with registry.open('x',encoding='utf-8') as out:
                json.dump(record,out);out.flush();os.fsync(out.fileno())
            DYNAMIC_PROJECTS[name]=record
        except BaseException:
            # Preserve partially created directories for explicit local inspection; never recursively delete.
            raise
        audit('project_created',project=name)
        return {'project':name,'head':head,'created':True,'managed':True}


def project_profile(project: str, directory: str = '.'):
    """Detect development stacks from safe manifests; suggest offline commands, never execute them."""
    root=path_for(project,directory)
    if not root.is_dir():raise ValueError('Expected a project directory')
    def present(name):
        p=root/name
        return not p.is_symlink() and p.is_file() and p.stat().st_nlink==1
    def json_manifest(name):
        if not present(name):return {}
        p=root/name
        if p.stat().st_size>MAX_FILE:raise ValueError('Manifest exceeds limit: '+name)
        value=json.loads(p.read_text())
        if not isinstance(value,dict):raise ValueError('Invalid manifest: '+name)
        return value
    plans=[]
    def plan(stack,manifest,tools,actions,dependency=None,details=None):
        plans.append({'stack':stack,'manifest':manifest,'tools':tools,'actions':actions,
                      'dependency':dependency,'details':details or {}})
    if present('package.json'):
        manifest=json_manifest('package.json')
        scripts=manifest.get('scripts',{})
        if not isinstance(scripts,dict):raise ValueError('Invalid package scripts')
        manager=manifest.get('packageManager','')
        if present('pnpm-lock.yaml') or (isinstance(manager,str) and manager.startswith('pnpm@')):
            manager='pnpm'
        elif present('yarn.lock') or (isinstance(manager,str) and manager.startswith('yarn@')):
            manager='yarn'
        else:manager='npm'
        actions={}
        for action in ('test','build','lint','typecheck','check'):
            if isinstance(scripts.get(action),str):
                actions[action]=[[manager,'run',action]]
        deps={**(manifest.get('dependencies') if isinstance(manifest.get('dependencies'),dict) else {}),
              **(manifest.get('devDependencies') if isinstance(manifest.get('devDependencies'),dict) else {})}
        framework=[x for x in ('react','next','vue','nuxt','svelte','@angular/core','express','vite','nestjs','@nestjs/core') if x in deps]
        dep={'manager':manager,'lockfile':next((x for x in ('npm-shrinkwrap.json','package-lock.json','pnpm-lock.yaml','yarn.lock') if present(x)),None),
             'offline_prepare':['npm','ci','--offline','--ignore-scripts','--no-audit','--no-fund'] if manager=='npm' and (present('package-lock.json') or present('npm-shrinkwrap.json')) else None}
        plan('javascript','package.json',['node',manager],actions,dep,{'frameworks':framework,'engines':manifest.get('engines',{})})
    if any(present(n) for n in ('pyproject.toml','requirements.txt','requirements.lock','setup.py','setup.cfg','Pipfile','uv.lock')) or any(p.is_file() and not p.is_symlink() for p in root.glob('*.py')):
        manifest=next((n for n in ('pyproject.toml','requirements.lock','requirements.txt','setup.py','setup.cfg','Pipfile','uv.lock') if present(n)),None)
        actions={'test':[['python3','-m','unittest','discover']]}
        if present('pytest.ini') or (present('pyproject.toml') and (root/'pyproject.toml').stat().st_size<=MAX_FILE and '[tool.pytest' in (root/'pyproject.toml').read_text()):
            actions={'test':[['python3','-m','pytest']]}
        plan('python',manifest,['python3'],actions,{'manager':'pip','lockfile':'requirements.lock' if present('requirements.lock') else None,'offline_prepare':None})
    if present('build.gradle') or present('build.gradle.kts'):
        plan('gradle','build.gradle' if present('build.gradle') else 'build.gradle.kts',['java','gradle'],
             {'test':[['gradle','--offline','--no-daemon','test']],'build':[['gradle','--offline','--no-daemon','build']]},
             {'manager':'gradle','lockfile':'gradle.lockfile' if present('gradle.lockfile') else None})
    if present('pom.xml'):
        plan('maven','pom.xml',['java','mvn'],{'test':[['mvn','-o','test']],'build':[['mvn','-o','package']]},{'manager':'maven'})
    if present('Cargo.toml'):
        plan('rust','Cargo.toml',['cargo','rustc'],{'test':[['cargo','test','--offline','--locked']],'build':[['cargo','build','--offline','--locked']]},{'manager':'cargo','lockfile':'Cargo.lock' if present('Cargo.lock') else None})
    if present('go.mod'):
        plan('go','go.mod',['go'],{'test':[['env','GOPROXY=off','GOSUMDB=off','GOTOOLCHAIN=local','go','test','-mod=readonly','./...']],'build':[['env','GOPROXY=off','GOSUMDB=off','GOTOOLCHAIN=local','go','build','-mod=readonly','./...']]},{'manager':'go','lockfile':'go.sum' if present('go.sum') else None})
    if present('CMakeLists.txt'):
        plan('cmake','CMakeLists.txt',['cmake','ctest'],{'build':[['cmake','-S','.','-B','build'],['cmake','--build','build']],'test':[['cmake','-S','.','-B','build'],['cmake','--build','build'],['ctest','--test-dir','build','--output-on-failure']]})
    elif present('Makefile') or present('makefile'):
        plan('make','Makefile' if present('Makefile') else 'makefile',['make'],{'build':[['make']]})
    if any(present(p.name) for p in root.glob('*.csproj')):
        manifest=next(p.name for p in sorted(root.glob('*.csproj')) if present(p.name))
        plan('dotnet',manifest,['dotnet'],{'build':[['dotnet','build','--no-restore',manifest]],'test':[['dotnet','test','--no-restore',manifest]]},{'manager':'nuget'})
    if present('Gemfile'):
        plan('ruby','Gemfile',['ruby','bundle'],{'test':[['bundle','exec','rake','test']]},{'manager':'bundler','lockfile':'Gemfile.lock' if present('Gemfile.lock') else None})
    if present('Dockerfile'):
        plan('docker','Dockerfile',['docker'],{}, {'manager':'local-approved-docker'})
    if present('index.html') and not any(p['stack']=='javascript' for p in plans):
        plan('static-web','index.html',['python3'],{})
    # Only report executables available in the sandbox system path or a configured staged runtime.
    available={}
    for tool in sorted({t for p in plans for t in p['tools']}):
        available[tool]=bool(shutil.which(tool,path='/usr/bin:/bin'))
    runtime_error=None
    try:
        _,_,provided=runtime_profile_args(project)
        available.update({tool:True for tool in provided})
    except (ValueError,OSError) as exc:runtime_error=str(exc)
    return {'project':project,'directory':directory,'stacks':plans,'system_tools':available,
            'managed':project in DYNAMIC_PROJECTS,'network':'disabled in jobs',
            'input_labels':sorted(PROJECT_CONFIG.get(project,{}).get('inputs',{})),
            'runtime_error':runtime_error,
            'note':'Plans are suggestions; custom test commands and unavailable dependencies require explicit selection.'}


def run_project_action(project: str, stack: str, action: str, directory: str = '.', timeout_seconds: int = 300):
    """Run an explicit detected stack action in one offline disposable snapshot."""
    profile=project_profile(project,directory)
    matched=[p for p in profile['stacks'] if p['stack']==stack]
    if len(matched)!=1 or action not in matched[0]['actions']:
        raise ValueError('No detected action; use explicit run_pipeline commands')
    plan=matched[0]
    missing=[t for t in plan['tools'] if not profile['system_tools'].get(t)]
    if missing:raise ValueError('Missing sandbox toolchain: '+', '.join(missing))
    return run_pipeline(project,plan['actions'][action],timeout_seconds,cwd=directory)


def task_path(task_id):
    if not valid_job_id(task_id):raise ValueError('Invalid task ID')
    return STATE/'tasks'/(task_id+'.json')


def save_task(record):
    path=task_path(record['id'])
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():raise ValueError('Unsafe task path')
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.task-')
    try:
        with os.fdopen(fd,'w') as out:
            json.dump(record,out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def get_task(task_id: str):
    """Read persistent task checklist and job evidence after a reconnect; no commands are replayed."""
    p=task_path(task_id)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>100000:raise ValueError('Unknown task')
    task=json.loads(p.read_text())
    if task.get('id')!=task_id:raise ValueError('Invalid task record')
    project_root(task['project'])
    return task


def create_task(project: str, goal: str, steps: list[str]):
    """Persist an explicit acceptance checklist for a multi-step development task."""
    project_root(project)
    if not goal.strip() or len(goal)>2000 or len(steps)<1 or len(steps)>30 or any(not isinstance(x,str) or not x.strip() or len(x)>500 for x in steps):
        raise ValueError('Invalid goal or checklist')
    with LOCK:
        task={'id':uuid.uuid4().hex,'project':project,'goal':goal,'created_at':time.time(),'revision':0,
              'steps':[{'description':x,'status':'pending','job_ids':[],'note':''} for x in steps]}
        save_task(task)
        return task


def update_task(task_id: str, expected_revision: int, step: int, status: str, job_ids: list[str], note: str = ''):
    """Record acceptance evidence with revision checking; passed jobs must actually have succeeded."""
    if status not in ('pending','running','passed','failed','blocked') or len(note)>1500 or len(job_ids)>20:
        raise ValueError('Invalid task status/evidence')
    with LOCK:
        task=get_task(task_id)
        if task['revision']!=expected_revision:raise ValueError('Task revision conflict')
        if type(step) is not int or not 0<=step<len(task['steps']):raise ValueError('Invalid step index')
        states=[get_job_status(jid) for jid in job_ids]
        if any(j['project']!=task['project'] for j in states):raise ValueError('Evidence belongs to another project')
        if status=='passed' and (not states or any(j['status']!='succeeded' for j in states)):
            raise ValueError('Passed step requires successful job evidence')
        task['steps'][step].update(status=status,job_ids=job_ids,note=note)
        task['revision']+=1;task['updated_at']=time.time()
        save_task(task)
        return task


def run_web_check(project: str, argv: list[str], port: int, path: str = '/', expected_text: str = '', browser: bool = False, cwd: str = '.', timeout_seconds: int = 90):
    """Start an app and verify loopback HTTP (or headless browser DOM) in one isolated job."""
    if type(port) is not int or not 1024<=port<=65535 or not path.startswith('/') or path.startswith('//') or any(c in path for c in '\r\n\0') or len(path)>1000:
        raise ValueError('Invalid local web endpoint')
    validate_job_request(project,argv,timeout_seconds,1,cwd)
    if len(expected_text)>2000:raise ValueError('Expected text too large')
    # The app, HTTP probe and optional browser all share the isolated network namespace.
    # No host port mapping, external URL, or weakened browser sandbox.
    runner="""import json,os,shutil,subprocess,sys,tempfile,time,urllib.request
a=json.loads(sys.argv[1]);url='http://127.0.0.1:'+str(a['port'])+a['path']
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs):raise RuntimeError('Redirect not allowed')
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
with tempfile.TemporaryDirectory() as d:
 with open(os.path.join(d,'app.log'),'w+') as log:
  app=subprocess.Popen(a['argv'],stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
  try:
   end=time.monotonic()+min(35,a['timeout']-5)
   while True:
    if app.poll() is not None:raise RuntimeError('App exited '+str(app.returncode))
    try:
     with opener.open(url,timeout=2) as r:
      body=r.read(2000001);status=r.status
     break
    except OSError:
     if time.monotonic()>=end:raise
     time.sleep(.2)
   if len(body)>2000000:raise RuntimeError('HTTP response too large')
   assert 200<=status<300,status
   print('HTTP PASS',status,len(body),flush=True)
   if a['browser']:
    exe=next((shutil.which(x) for x in ('chromium','chromium-browser','google-chrome') if shutil.which(x)),None)
    if not exe:raise RuntimeError('Headless Chromium not installed in sandbox')
    cmd=[exe,'--headless','--disable-gpu','--no-first-run','--user-data-dir='+os.path.join(d,'browser'),'--dump-dom',url]
    result=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=max(3,a['timeout']-40),check=True)
    body=result.stdout
    if len(body)>2000000:raise RuntimeError('DOM too large')
    print('BROWSER DOM PASS',len(body),flush=True)
   if a['expected'] and a['expected'].encode() not in body:raise AssertionError('Expected text absent')
   print('WEB CHECK PASS',flush=True)
  finally:
   if app.poll() is None:
    app.terminate()
    try:app.wait(timeout=3)
    except subprocess.TimeoutExpired:app.kill();app.wait()
   log.seek(0);print(log.read(12000),flush=True)
"""
    payload=json.dumps({'argv':argv,'port':port,'path':path,'expected':expected_text,'browser':browser,'timeout':timeout_seconds})
    if len(payload)>8192:raise ValueError('Web check payload too large')
    if timeout_seconds<15:raise ValueError('Web check needs at least 15 seconds')
    return _enqueue(project,['python3','-c',runner,payload],timeout_seconds,cwd=cwd)


def dependency_folder(request_id):
    if not valid_job_id(request_id):raise ValueError('Invalid dependency request ID')
    base=STATE/'dependency-requests';folder=base/request_id
    if base.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise ValueError('Dependency request not found')
    return folder


def get_dependency_bundle_status(request_id: str):
    """Inspect a local dependency-preparation request; never performs a network fetch."""
    folder=dependency_folder(request_id);path=folder/'request.json'
    if path.is_symlink() or not path.is_file() or path.stat().st_size>32768:
        raise ValueError('Invalid dependency record')
    record=json.loads(path.read_text())
    if record.get('id')!=request_id or record.get('manager') not in ('pip','npm'):
        raise ValueError('Invalid dependency record')
    project_root(record['project'])
    return record


def request_dependency_bundle(project: str, manager: str, directory: str = '.'):
    """Queue a reviewable manifest-bound dependency request. Only the local operator can fetch."""
    if manager not in ('pip','npm'):raise ValueError('Supported dependency managers: pip, npm')
    directory=Path(directory).as_posix()
    root=path_for(project,directory)
    if not root.is_dir():raise ValueError('Expected manifest directory')
    names=('requirements.lock',) if manager=='pip' else ('package.json','package-lock.json')
    files={}
    for name in names:
        relative=(Path(directory)/name).as_posix()
        info=read_file(project,relative)
        files[relative]=info['sha256']
    with LOCK:
        base=STATE/'dependency-requests';base.mkdir(mode=0o700,parents=True,exist_ok=True)
        if base.is_symlink():raise ValueError('Invalid dependency request directory')
        entries=list(base.iterdir())
        if len(entries)>=256:raise ValueError('Dependency request limit reached; local retention review required')
        for folder in entries:
            if not valid_job_id(folder.name):continue
            try: existing=get_dependency_bundle_status(folder.name)
            except (OSError,ValueError,KeyError):continue
            if existing.get('project')==project and existing.get('manager')==manager and existing.get('manifest_hashes')==files and existing.get('status') in ('awaiting_approval','ready'):
                return existing
        rid=uuid.uuid4().hex;folder=base/rid;folder.mkdir(mode=0o700)
        record={'id':rid,'project':project,'manager':manager,'directory':directory,'manifest_hashes':files,
                'status':'awaiting_approval','created_at':time.time()}
        write_build_record(folder,record)
    audit('dependency_requested',id=rid,project=project,manager=manager)
    return record


def approved_dependency_bundle(request_id,project,manager=None):
    record=get_dependency_bundle_status(request_id)
    if record['project']!=project or (manager and record['manager']!=manager) or record['status']!='ready':
        raise ValueError('Dependency bundle is not locally approved for this project/manager')
    p=dependency_folder(request_id)/'bundle.zip'
    if p.is_symlink() or not p.is_file() or p.stat().st_nlink!=1 or p.stat().st_size>1_100_000_000:
        raise ValueError('Invalid approved dependency bundle')
    expected=record.get('bundle_sha256','')
    if not re.fullmatch(r'[a-f0-9]{64}',expected):raise ValueError('Missing bundle digest')
    return p,expected


def run_with_dependencies(project: str, manager: str, bundle_label: str, commands: list[list[str]], cwd: str = '.', timeout_seconds: int = 600):
    """Install hash-pinned local wheel/npm bundles offline and execute explicit commands in one sandbox."""
    if manager not in ('pip','npm') or not valid_label(bundle_label):
        raise ValueError('Supported dependency bundles: pip or npm')
    config=PROJECT_CONFIG.get(project,{})
    request_id=None
    match=re.fullmatch(r'dependency-([a-f0-9]{32})\.zip',bundle_label)
    if match:
        request_id=match.group(1)
        approved_dependency_bundle(request_id,project,manager)
        record=get_dependency_bundle_status(request_id)
        if Path(cwd).as_posix()!=record['directory']:raise ValueError('Bundle belongs to another manifest directory')
    elif bundle_label not in config.get('inputs',{}) or not re.fullmatch(r'[a-f0-9]{64}',config.get('input_hashes',{}).get(bundle_label,'')):
        raise ValueError('Bundle must be a locally registered, SHA256-pinned input')
    if not commands or len(commands)>20:
        raise ValueError('Select 1–20 commands')
    for cmd in commands:validate_job_request(project,cmd,timeout_seconds,1,cwd)
    runner="""import json,os,pathlib,shutil,stat,subprocess,sys,tempfile,zipfile
a=json.loads(sys.argv[1])
with tempfile.TemporaryDirectory(prefix='offline-deps-') as d:
 root=pathlib.Path(d)
 with zipfile.ZipFile('/inputs/'+a['label']) as z:
  entries=z.infolist()
  if len(entries)>60000 or sum(x.file_size for x in entries)>1000000000:raise ValueError('Bundle too large')
  seen=set()
  for entry in entries:
   p=pathlib.PurePosixPath(entry.filename);mode=(entry.external_attr>>16)&0xffff
   if p.is_absolute() or '..' in p.parts or not p.parts or entry.filename in seen or stat.S_ISLNK(mode) or '\\\\\\\\' in entry.filename:raise ValueError('Unsafe bundle entry')
   if a['manager']=='pip':
    valid=(entry.filename=='requirements.lock' or (len(p.parts)==2 and p.parts[0]=='wheels' and p.suffix=='.whl'))
   else:
    valid=(entry.filename in ('package.json','package-lock.json') or (len(p.parts)>2 and p.parts[:2]==('cache','_cacache')))
   if not valid or entry.is_dir():raise ValueError('Unexpected bundle entry '+entry.filename)
   seen.add(entry.filename)
   target=root.joinpath(*p.parts);target.parent.mkdir(parents=True,exist_ok=True)
   with z.open(entry) as src,target.open('xb') as dst:shutil.copyfileobj(src,dst)
 env=dict(os.environ)
 if a['manager']=='pip':
  def normalized(p):return '\\n'.join(x.strip() for x in p.read_text().splitlines() if x.strip() and not x.strip().startswith('#'))
  if not pathlib.Path('requirements.lock').is_file() or normalized(pathlib.Path('requirements.lock'))!=normalized(root/'requirements.lock'):raise ValueError('Python lock differs from bundle')
  deps=root/'installed'
  subprocess.run(['python3','-m','pip','--isolated','install','--no-index','--find-links',str(root/'wheels'),'--require-hashes','--target',str(deps),'-r',str(root/'requirements.lock')],check=True)
  env['PYTHONPATH']=str(deps)+os.pathsep+env.get('PYTHONPATH','')
 else:
  for name in ('package.json','package-lock.json'):
   if pathlib.Path(name).read_bytes()!=(root/name).read_bytes():raise ValueError('npm manifest differs from reviewed bundle: '+name)
  subprocess.run(['npm','ci','--offline','--ignore-scripts','--no-audit','--no-fund','--cache',str(root/'cache'),'--userconfig=/dev/null','--globalconfig=/dev/null'],check=True)
 for i,cmd in enumerate(a['commands']):
  print('STEP',i+1,cmd[0],flush=True)
  subprocess.run(cmd,env=env,check=True)
"""
    payload=json.dumps({'manager':manager,'label':bundle_label,'commands':commands})
    if len(payload)>8192:raise ValueError('Dependency pipeline payload too large')
    return _enqueue(project,['python3','-c',runner,payload],timeout_seconds,cwd=cwd,dependency_request=request_id)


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
    variants = {'status': ['status', '--short', '--branch'], 'diff': ['diff', '--no-ext-diff', '--no-textconv'], 'staged': ['diff', '--cached', '--no-ext-diff', '--no-textconv'], 'log': ['log', '-10', '--oneline'], 'head': ['rev-parse','HEAD'], 'branch': ['branch','--show-current'], 'untracked': ['ls-files','--others','--exclude-standard']}
    if mode not in variants: raise ValueError('Invalid Git mode')
    base = project_root(project)
    cmd = ['/usr/bin/git', '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '-C', str(base), *variants[mode]]
    with tempfile.TemporaryFile() as out:
        r = subprocess.run(cmd, env=ENV, stdout=out, stderr=subprocess.STDOUT, timeout=20)
        out.seek(0)
        data = out.read(MAX_FILE + 1)
    audit('git_inspect', project=project, mode=mode)
    return {'exit_code': r.returncode, 'output': data[:MAX_FILE].decode('utf-8', 'replace'), 'truncated': len(data)>MAX_FILE}


SOURCE_EXTENSIONS={'.py','.js','.jsx','.ts','.tsx','.java','.kt','.kts','.c','.cc','.cpp','.h','.hpp','.cs','.go','.rs','.rb','.lua','.swift','.scala','.sh'}


def reviewed_source_path(relative):
    """Local exact-byte exception for source-code filename false positives, never denied directories or key files."""
    if not isinstance(relative,str):return False
    p=Path(relative)
    return (not p.is_absolute() and bool(p.parts) and p.as_posix()==relative
            and all(allowed(x) and x not in ('.','..') for x in p.parts[:-1])
            and p.suffix.lower() in SOURCE_EXTENSIONS and not allowed(p.name)
            and p.name.lower() not in DENY and not p.name.lower().startswith('.env')
            and not p.name.startswith('.') and not p.name.lower().startswith(('id_rsa','id_ed25519')))


def reviewed_java_path(relative):
    """Compatibility predicate for previously approved Java source entries."""
    p=Path(relative)
    return reviewed_source_path(relative) and p.parts[:3] in (('src','main','java'),('src','test','java')) and re.fullmatch(r'[A-Za-z][A-Za-z0-9]*Credentials\.java',p.name) is not None


def reviewed_project_sources(project):
    cfg=PROJECT_CONFIG.get(project,{})
    old=cfg.get('reviewed_java_sources',{})
    new=cfg.get('reviewed_sources',{})
    if not isinstance(old,dict) or not isinstance(new,dict) or any(not reviewed_java_path(p) for p in old):
        raise ValueError('Invalid reviewed source configuration')
    if any(p in new and new[p]!=h for p,h in old.items()):
        raise ValueError('Conflicting reviewed source approvals')
    return {**old,**new}


def snapshot(src, dst, exclude=(), cancel=None, reviewed_sources=None):
    # Explicit relative top-level excludes only; never silently ignore unreadable source files.
    excluded = set(exclude)
    if any(not isinstance(x, str) or Path(x).name != x or x in ('', '.', '..') for x in excluded):
        raise ValueError('snapshot exclusions must be top-level names')
    reviewed_sources=reviewed_sources or {}
    if not isinstance(reviewed_sources,dict) or any(not reviewed_source_path(p) or not isinstance(h,str) or not re.fullmatch(r'[a-f0-9]{64}',h) for p,h in reviewed_sources.items()):
        raise ValueError('Invalid local reviewed source approval')
    seen_approved=set()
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
            relative=p.relative_to(src).as_posix()
            approved=reviewed_sources.get(relative)
            if (not allowed(filename) and not approved) or p.is_symlink() or (base == src and filename in excluded): continue
            info = p.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1: continue
            if approved:
                if info.st_size>MAX_FILE: raise ValueError('Reviewed source too large: '+relative)
                with p.open('rb') as stream: data=stream.read(MAX_FILE+1)
                if len(data)>MAX_FILE or digest(data)!=approved or b'\0' in data:
                    raise ValueError('Reviewed source changed; local review required: '+relative)
                data.decode('utf-8')
                seen_approved.add(relative)
            count += 1; total += info.st_size
            if total > MAX_SNAPSHOT or count > MAX_ENTRIES:
                raise ValueError('Snapshot size/entry limit exceeded')
            if approved:
                # Copy the exact reviewed bytes, not a second unverified read.
                (target/filename).write_bytes(data)
                os.chmod(target/filename,stat.S_IMODE(info.st_mode)&0o777)
            else: shutil.copy2(p, target / filename)
    if set(reviewed_sources)!=seen_approved:
        raise ValueError('Reviewed source unavailable in snapshot; local review required')


RUNTIME_ENV_RESERVED={'PATH','HOME','LANG','PWD','SHELL','USER','LOGNAME','TERM','LD_PRELOAD','LD_LIBRARY_PATH','BASH_ENV','ENV','PYTHONPATH','PYTHONHOME'}


def runtime_root(project):
    # Fixed dedicated staging area only; no configuration-supplied host paths.
    base=Path.home()/'.local/share/wsl-dev-harness-runtime'
    root=base/project
    if base.is_symlink() or root.is_symlink() or not root.is_dir() or root.resolve().parent!=base.resolve():
        raise ValueError('Runtime not prepared by local operator')
    return root


def runtime_profiles(project):
    cfg=PROJECT_CONFIG.get(project,{})
    profiles=cfg.get('runtime_profiles',{})
    if not isinstance(profiles,dict):raise ValueError('Invalid configured runtime profiles')
    local_dir=STATE/'runtime-profiles'
    local=local_dir/(project+'.json')
    if local_dir.is_symlink() or local.is_symlink():raise ValueError('Unsafe local runtime profile')
    if local.exists():
        if not local.is_file() or local.stat().st_size>65536:raise ValueError('Invalid local runtime record')
        data=json.loads(local.read_text())
        if data.get('project')!=project or data.get('identity')!=dynamic_identity(project_root(project)) or not isinstance(data.get('profiles'),dict):
            raise ValueError('Local runtime profile project identity changed')
        if set(profiles)&set(data['profiles']):raise ValueError('Conflicting runtime profile definitions')
        profiles={**profiles,**data['profiles']}
    if len(profiles)>12:
        raise ValueError('Invalid local runtime profile configuration')
    # Read-only compatibility translation; the sandbox runner has no Java-specific branch.
    if cfg.get('java_runtime'):
        legacy={'jdk':{'bins':['bin'],'executables':['java'],'env':{'JAVA_HOME':'/toolchains/jdk'}},
                'gradle':{'bins':['bin'],'executables':['gradle'],'env':{'GRADLE_USER_HOME':'/tmp/gradle'}}}
        root=runtime_root(project)
        if (root/'dependency-cache').exists():
            legacy['dependency-cache']={'bins':[],'executables':[],'env':{'GRADLE_RO_DEP_CACHE':'/toolchains/dependency-cache'}}
        if set(legacy)&set(profiles):raise ValueError('Conflicting legacy/runtime profiles')
        profiles={**legacy,**profiles}
    return profiles


def runtime_profile_args(project,profiles=None):
    if profiles is None:profiles=runtime_profiles(project)
    if not isinstance(profiles,dict) or len(profiles)>12:raise ValueError('Invalid runtime profile count')
    if not profiles:return [],[],[]
    root=runtime_root(project)
    mounts=['--dir','/toolchains'];paths=[];variables={};available=[]
    for name,spec in profiles.items():
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) or not allowed(name) or not isinstance(spec,dict) or set(spec)-{'bins','executables','env'}:
            raise ValueError('Invalid runtime profile')
        source=root/name;target='/toolchains/'+name
        if source.is_symlink() or not source.is_dir() or source.resolve().parent!=root.resolve():
            raise ValueError('Missing staged runtime: '+name)
        bins=spec.get('bins',[]);executables=spec.get('executables',[]);env=spec.get('env',{})
        if not isinstance(bins,list) or len(bins)>8 or not isinstance(executables,list) or len(executables)>32 or not isinstance(env,dict) or len(env)>16:
            raise ValueError('Invalid runtime declaration')
        resolved_bins=[]
        for entry in bins:
            if not isinstance(entry,str) or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*',entry):
                raise ValueError('Invalid runtime bin path')
            d=source/entry
            if not d.is_dir() or not d.resolve().is_relative_to(source.resolve()):
                raise ValueError('Runtime bin directory missing or outside staging')
            resolved_bins.append(d);paths.append(target+'/'+entry)
        for exe in executables:
            if not isinstance(exe,str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,80}',exe) or exe in ('.','..') or not allowed(exe):
                raise ValueError('Invalid runtime executable')
            if not any((d/exe).is_file() and (d/exe).resolve().is_relative_to(source.resolve()) and os.access(d/exe,os.X_OK) for d in resolved_bins):
                raise ValueError('Missing staged executable: '+exe)
            available.append(exe)
        for key,value in env.items():
            if not isinstance(key,str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}',key) or key in RUNTIME_ENV_RESERVED or key in variables:
                raise ValueError('Invalid runtime environment variable')
            if not isinstance(value,str) or len(value)>512 or not (value==target or value.startswith(target+'/') or value.startswith('/tmp/')) or any(x in ('.','..') for x in Path(value).parts) or '\0' in value or '\n' in value:
                raise ValueError('Runtime env must refer to own mount or sandbox /tmp')
            variables[key]=value
        mounts.extend(['--ro-bind',str(source),target])
    flags=['--setenv','PATH',':'.join(paths+['/usr/bin','/bin'])]
    for key,value in variables.items():flags.extend(['--setenv',key,value])
    return mounts,flags,sorted(set(available))


def java_runtime_args(project):
    """Deprecated compatibility wrapper for old callers."""
    mounts,env,_=runtime_profile_args(project)
    return mounts,env


def additional_resource_slots():
    """Estimate spare worker slots from live memory and disk within the startup ceiling."""
    try:
        mem=int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))) // 1024
        memory=max(0,(mem-max(1024,int(CONFIG.get('reserve_memory_mib',2048)))) // max(512,int(CONFIG.get('memory_per_worker_mib',1536))))
        disk=max(0,(shutil.disk_usage(ROOT if ROOT.exists() else Path.home()).free-10*1024**3)//MAX_SNAPSHOT)
        return min(memory,disk,WORKERS)
    except (OSError,StopIteration,ValueError):
        return 0


def admission_capacity():
    return min(WORKERS,ACTIVE_WEIGHT+additional_resource_slots())


def relative_job_cwd(work,cwd):
    rel=Path(cwd)
    if rel.is_absolute() or '..' in rel.parts or any(not allowed(x) for x in rel.parts):
        raise ValueError('Invalid working directory')
    p=work
    for part in rel.parts:
        p=p/part
        if p.is_symlink(): raise ValueError('Symlinked working directory')
    if not p.is_dir() or not p.resolve().is_relative_to(work.resolve()):
        raise ValueError('Working directory missing or outside snapshot')
    return '/work' if not rel.parts else '/work/'+rel.as_posix()


def validate_terminal_size(rows,columns):
    if type(rows) is not int or type(columns) is not int or not 5<=rows<=200 or not 20<=columns<=500:
        raise ValueError('Terminal size out of range')


def terminal_size(fd,rows,columns):
    validate_terminal_size(rows,columns)
    fcntl.ioctl(fd,termios.TIOCSWINSZ,struct.pack('HHHH',rows,columns,0,0))


def stop_process(proc):
    if proc.poll() is None:
        try: os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError: pass
    return proc.wait()


def run_pty(job_id,cmd,timeout,log,rows,columns):
    """PTY-backed stdio for an isolated process, without granting a host terminal."""
    master,slave=pty.openpty()
    proc=None
    reason=None
    try:
        terminal_size(slave,rows,columns)
        os.set_blocking(master,False)
        proc=subprocess.Popen(cmd,env=ENV,stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
        os.close(slave);slave=None
        with LOCK: TERMINALS[job_id]=master
        deadline=time.monotonic()+timeout
        with log.open('wb') as out:
            while True:
                if CANCEL[job_id].is_set(): reason='cancelled'
                elif time.monotonic()>=deadline: reason='timeout'
                elif out.tell()>=MAX_LOG: reason='log_limit'
                if reason:
                    stop_process(proc);break
                ready,_,_=select.select([master],[],[],0.2)
                if ready:
                    try: data=os.read(master,min(65536,MAX_LOG-out.tell()))
                    except OSError as exc:
                        if exc.errno==errno.EIO: break
                        if exc.errno==errno.EAGAIN: continue
                        raise
                    if not data: break
                    out.write(data);out.flush()
                elif proc.poll() is not None: break
            if out.tell()>=MAX_LOG and reason is None: reason='log_limit'
        try: rc=proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            rc=stop_process(proc)
            if reason is None: reason='failed'
        return rc,reason
    finally:
        with LOCK:
            TERMINALS.pop(job_id,None)
            os.close(master)
        if slave is not None: os.close(slave)
        if proc is not None and proc.poll() is None: stop_process(proc)


def job_worker(job, base, argv, timeout, previous=None, cwd='.', interactive=False, rows=24, columns=100, dependency_request=None):
    global ACTIVE_WEIGHT
    acquired = False
    weight = job.get('weight', 1)
    jid = job['id']
    folder = STATE / 'jobs' / jid
    log = folder / 'output.log'
    try:
        with SCHEDULE:
            queue_deadline=time.monotonic()+max(30,min(3600,int(CONFIG.get('queue_timeout_seconds',900))))
            while not CANCEL[jid].is_set() and ACTIVE_WEIGHT + weight > admission_capacity():
                if time.monotonic()>=queue_deadline:
                    job.update(status='failed',error='Resource admission timeout; reduce weight or free resources')
                    return
                SCHEDULE.wait(timeout=0.5)
            if CANCEL[jid].is_set():
                job['status'] = 'cancelled'
                return
            ACTIVE_WEIGHT += weight
            acquired = True
            job.update(status='running', started_at=time.time())
            persist_job(job)
        folder.mkdir(mode=0o700, parents=True)
        work = folder / 'work'
        snapshot(base if previous is None else STATE / 'jobs' / previous / 'work', work, PROJECT_CONFIG.get(job['project'], {}).get('snapshot_exclude', []) if previous is None else [], CANCEL[jid], reviewed_project_sources(job['project']))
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
            approved_hash=PROJECT_CONFIG.get(job['project'], {}).get('input_hashes', {}).get(label)
            if approved_hash is not None:
                with src.open('rb') as stream: actual_hash=hashlib.file_digest(stream,'sha256').hexdigest()
                if not re.fullmatch(r'[a-f0-9]{64}',approved_hash) or actual_hash!=approved_hash:
                    raise ValueError('Approved input hash changed: '+label)
            cmd += ['--ro-bind', str(src.resolve()), '/inputs/' + label]
        if dependency_request:
            source,expected=approved_dependency_bundle(dependency_request,job['project'])
            with source.open('rb') as stream: actual=hashlib.file_digest(stream,'sha256').hexdigest()
            if actual!=expected:raise ValueError('Approved dependency bundle digest changed')
            cmd += ['--ro-bind',str(source),'/inputs/dependency-'+dependency_request+'.zip']
        runtime_mounts,runtime_env,_ = runtime_profile_args(job['project'])
        cmd += runtime_mounts + ['--chdir',relative_job_cwd(work,cwd),'--clearenv','--setenv','PATH','/usr/bin:/bin','--setenv','HOME','/tmp','--setenv','LANG','C.UTF-8'] + runtime_env + ['--',*argv]
        if interactive:
            cmd[-len(argv)-1:-len(argv)-1] = ['--setenv','TERM','xterm']
            rc,reason=run_pty(jid,cmd,timeout,log,rows,columns)
        else:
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
        with SCHEDULE:
            job['finished_at'] = time.time()
            if acquired: ACTIVE_WEIGHT -= weight
            SCHEDULE.notify_all()
            persist_job(job)
        audit('job_finished', id=jid, status=job['status'])


def run_command(project: str, argv: list[str], timeout_seconds: int = 120, weight: int = 1, cwd: str = '.'):
    """Queue a sandbox command; weight reserves worker slots for resource-heavy builds."""
    return _enqueue(project, argv, timeout_seconds, weight,cwd=cwd)


def validate_job_request(project,argv,timeout_seconds,weight,cwd):
    base=project_root(project)
    rel=Path(cwd)
    if rel.is_absolute() or '..' in rel.parts or any(not allowed(x) for x in rel.parts): raise ValueError('Invalid working directory')
    if not shutil.which('bwrap'): raise ValueError('bubblewrap not installed; command execution disabled')
    if not isinstance(argv,list) or not argv or len(argv)>80 or any(not isinstance(a,str) or not a or len(a)>8192 or '\0' in a for a in argv): raise ValueError('Invalid argv')
    if type(weight) is not int or not 1 <= weight <= WORKERS: raise ValueError('Invalid worker weight')
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 1800: raise ValueError('Timeout must be 1–1800 seconds')
    return base


def _enqueue(project, argv, timeout_seconds, weight=1, previous=None, cwd='.', interactive=False, rows=24, columns=100, dependency_request=None):
    base=validate_job_request(project,argv,timeout_seconds,weight,cwd)
    with LOCK,deployment_admission():
        if sum(j['status'] in ('queued','running') for j in JOBS.values()) >= WORKERS * 4: raise ValueError('Queue full')
        jid = uuid.uuid4().hex
        job = {'id': jid, 'project':project, 'status':'queued', 'created_at':time.time(), 'weight':weight, 'parent_job':previous,'cwd':cwd,'interactive':interactive}
        persist_job(job)
        JOBS[jid]=job
        CANCEL[jid]=threading.Event()
        audit('job_queued', id=jid, project=project, executable=Path(argv[0]).name)
        POOL.submit(job_worker, job, base, argv, timeout_seconds, previous,cwd,interactive,rows,columns,dependency_request)
        return dict(job)


def get_deployment_status(release_id: str):
    """Read independent supervisor status for an exact release; no host commands."""
    if not re.fullmatch(r'[a-f0-9]{64}',release_id):raise ValueError('Invalid release ID')
    base=STATE/'deploy-queue';p=base/(release_id+'.json')
    if base.is_symlink() or p.is_symlink() or not p.is_file() or p.stat().st_size>65536:
        raise ValueError('Deployment request not found')
    record=json.loads(p.read_text())
    if record.get('id')!=release_id:raise ValueError('Invalid deployment record')
    logbase=STATE/'deploy-logs';log=logbase/(release_id+'.log')
    output=''
    if not logbase.is_symlink() and not log.is_symlink() and log.is_file():
        with log.open('rb') as f:
            f.seek(max(0,log.stat().st_size-16000))
            output=f.read(16000).decode('utf-8','replace')
    return {'request':record,'log_tail':output}


def request_deployment(release_id: str):
    """Queue a previously locally approved exact release, never arbitrary source or host commands."""
    if not re.fullmatch(r'[a-f0-9]{64}',release_id):raise ValueError('Invalid release ID')
    root=STATE/'approved-releases';release=root/release_id;manifest=release/'manifest.json'
    if any(p.is_symlink() for p in (root,release,manifest)) or not manifest.is_file() or manifest.stat().st_size>65536:
        raise ValueError('Release has not been locally approved')
    approved=json.loads(manifest.read_text())
    if approved.get('id')!=release_id:raise ValueError('Invalid approval')
    queue=STATE/'deploy-queue'
    with LOCK:
        queue.mkdir(mode=0o700,parents=True,exist_ok=True)
        if queue.is_symlink():raise ValueError('Unsafe queue')
        p=queue/(release_id+'.json')
        if p.exists():return get_deployment_status(release_id)['request']
        if len(list(queue.glob('*.json')))>=256:raise ValueError('Deployment history limit reached; local review required')
        data={'id':release_id,'status':'queued','created_at':time.time(),'local_bootstrap':False}
        try:
            with p.open('x') as f:
                json.dump(data,f);f.flush();os.fsync(f.fileno())
        except FileExistsError:return get_deployment_status(release_id)['request']
        audit('deployment_requested',release_id=release_id)
        return data


@contextlib.contextmanager
def deployment_admission():
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=STATE/'deployment-admission.lock'
    if path.is_symlink():raise ValueError('Unsafe admission lock')
    with path.open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        drain=STATE/'deployment-drain.json'
        if drain.exists() or drain.is_symlink():
            raise ValueError('Deployment draining; new jobs temporarily paused')
        yield


def get_job_status(job_id: str):
    """Return queued/running/terminal job status."""
    with LOCK:
        if job_id not in JOBS: raise ValueError('Unknown job')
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
        SCHEDULE.notify_all()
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



def search_code(project: str, query: str, directory: str = '.', limit: int = 100):
    """Search literal text in bounded UTF-8 project files; returns paths and line numbers."""
    if not query or len(query) > 512 or '\n' in query: raise ValueError('Invalid query')
    root = project_root(project)
    start = path_for(project, directory)
    if not start.is_dir(): raise ValueError('Not a directory')
    cap = min(max(limit, 1), 300)
    matches = []; scanned = 0; scanned_bytes = 0
    exclusions = set(PROJECT_CONFIG.get(project, {}).get('snapshot_exclude', []))
    for directory_path, dirs, files in os.walk(start, followlinks=False):
        base = Path(directory_path)
        dirs[:] = sorted(d for d in dirs if allowed(d) and not (base/d).is_symlink() and (base != root or d not in exclusions))
        for name in sorted(files):
            if scanned >= 15000 or scanned_bytes >= 64*1024**2:
                return {'matches':matches,'scanned':scanned,'truncated':True}
            candidate = base/name
            if not allowed(name) or candidate.is_symlink() or (base == root and name in exclusions): continue
            try:
                st = candidate.stat()
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_FILE: continue
                scanned += 1; scanned_bytes += st.st_size
                data = candidate.read_bytes()
                if b'\0' in data: continue
                contents = data.decode('utf-8')
            except (OSError, UnicodeError): continue
            for number,line in enumerate(contents.splitlines(),1):
                if query in line:
                    matches.append({'path':str(candidate.relative_to(root)),'line':number,'text':line[:500]})
                    if len(matches) >= cap: return {'matches':matches,'scanned':scanned,'truncated':True}
    return {'matches':matches,'scanned':scanned,'truncated':False}


def apply_changes(project: str, changes: list[dict[str,str]]):
    """Apply a batch of guarded text writes/deletes with preflight and best-effort rollback. No directory creation."""
    if not changes or len(changes)>50: raise ValueError('Batch must contain 1–50 changes')
    with LOCK:
        prepared=[]; seen=set(); total=0
        for change in changes:
            action=change.get('action','write'); relative=change['path']; expected=change['expected_sha256']
            if action not in ('write','delete'): raise ValueError('Invalid action')
            p=path_for(project,relative,missing=True)
            if p in seen or not p.parent.is_dir(): raise ValueError('Duplicate path or missing parent')
            seen.add(p)
            old=None; mode=0o600
            if p.exists():
                before=read_file(project,relative)
                if before['sha256']!=expected: raise ValueError('Batch preflight SHA256 conflict: '+relative)
                old=before['text']; mode=stat.S_IMODE(p.stat().st_mode)
            elif expected!='NEW' or action=='delete': raise ValueError('Batch preflight missing path: '+relative)
            if action=='write' and 'text' not in change: raise ValueError('Missing write text')
            new=change['text'] if action=='write' else None
            if new is not None and (len(new.encode())>MAX_FILE or '\0' in new): raise ValueError('Invalid text')
            total+=len((old or '').encode())+len((new or '').encode())
            if total>8*MAX_FILE: raise ValueError('Batch size limit')
            prepared.append((relative,p,expected,old,new,mode))
        applied=[]
        try:
            for relative,p,expected,old,new,mode in prepared:
                if new is None: delete_file(project,relative,expected)
                else: write_file(project,relative,new,expected)
                applied.append((relative,p,old,new,mode))
        except Exception as exc:
            failures=[]
            for relative,p,old,new,mode in reversed(applied):
                try:
                    if old is None: delete_file(project,relative,digest(new.encode()))
                    else:
                        restored=write_file(project,relative,old,'NEW' if new is None else digest(new.encode()))
                        os.chmod(p,mode)
                except Exception as restore: failures.append({'path':relative,'error':str(restore)})
            audit('batch_failed',project=project,rollback_failures=failures)
            raise RuntimeError(f'Batch failed: {exc}; rollback failures: {failures}') from exc
        audit('batch_applied',project=project,count=len(applied))
        return {'applied':len(applied),'paths':[x[0] for x in applied]}


def run_pipeline(project: str, commands: list[list[str]], timeout_seconds: int = 300, weight: int = 1, cwd: str = '.'):
    """Execute multiple argv commands sequentially in one isolated snapshot, stop on first nonzero exit."""
    if not commands or len(commands)>20: raise ValueError('Pipeline must contain 1–20 commands')
    if any(not cmd or len(cmd)>80 or any(not isinstance(a,str) or not a or '\0' in a or len(a)>8192 for a in cmd) for cmd in commands):
        raise ValueError('Invalid pipeline argv')
    payload=json.dumps(commands,ensure_ascii=False)
    if len(payload)>8192: raise ValueError('Pipeline payload too large')
    runner = "import json,sys,subprocess\nfor i,c in enumerate(json.loads(sys.argv[1])):\n print('STEP',i+1,c[0],flush=True)\n r=subprocess.run(c)\n if r.returncode: sys.exit(r.returncode)"
    return _enqueue(project,['python3','-c',runner,payload],timeout_seconds,weight,cwd=cwd)


def continue_job(job_id: str, argv: list[str], timeout_seconds: int = 300, weight: int = 1, cwd: str = '.'):
    """Fork a completed job workspace into a new sandbox, retaining generated files without changing source."""
    with LOCK:
        previous=get_job_status(job_id)
        if previous['status'] not in ('succeeded','failed') or 'exit_code' not in previous or not (STATE/'jobs'/job_id/'work').is_dir():
            raise ValueError('Only completed executed jobs can be continued')
        return _enqueue(previous['project'],argv,timeout_seconds,weight,job_id,cwd=cwd)


def list_jobs(project: str = '', limit: int = 50):
    """List recent jobs and scheduler occupancy, including recovered metadata."""
    if project: project_root(project)
    with LOCK:
        jobs=sorted((dict(j) for j in JOBS.values() if not project or j['project']==project), key=lambda j:j.get('created_at',0), reverse=True)
        return {'jobs':jobs[:min(max(limit,1),200)],'worker_slots':WORKERS,'active_weight':ACTIVE_WEIGHT,'admission_capacity':admission_capacity(),'active_jobs':sum(j['status'] in ('queued','running') for j in JOBS.values())}



def read_job_file(job_id: str, path: str):
    """Read a bounded text file from a completed isolated job, including its SHA256."""
    job=get_job_status(job_id)
    if job['status'] not in ('succeeded','failed') or 'exit_code' not in job:
        raise ValueError('Job did not complete execution')
    base=STATE/'jobs'/job_id/'work'
    if not base.is_dir() or base.is_symlink(): raise ValueError('Job workspace missing')
    rel=Path(path)
    if rel.is_absolute() or not rel.parts or '..' in rel.parts or any(not allowed(x) for x in rel.parts): raise ValueError('Invalid job path')
    p=base
    for component in rel.parts:
        p=p/component
        if p.is_symlink(): raise ValueError('Symlinks not permitted')
    if not p.resolve().is_relative_to(base.resolve()): raise ValueError('Outside job workspace')
    info=p.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>MAX_FILE: raise ValueError('Invalid job file')
    data=p.read_bytes()
    if len(data)>MAX_FILE or b'\0' in data: raise ValueError('Invalid job text')
    return {'path':path,'sha256':digest(data),'text':data.decode('utf-8')}


def apply_job_changes(job_id: str, files: list[dict[str,str]]):
    """Explicitly copy selected successful sandbox text outputs to source using both source and job SHA256."""
    job=get_job_status(job_id)
    if job['status']!='succeeded': raise ValueError('Only successful jobs may apply outputs')
    if not files or len(files)>50: raise ValueError('Select 1–50 files explicitly')
    changes=[]
    with LOCK:
        for item in files:
            info=read_job_file(job_id,item['path'])
            if info['sha256']!=item['job_sha256']: raise ValueError('Job output SHA256 conflict')
            changes.append({'path':item['path'],'text':info['text'],'expected_sha256':item['expected_sha256']})
        return apply_changes(job['project'],changes)


def make_directory(project: str, path: str):
    """Create one new project directory; no recursive creation or overwrite."""
    with LOCK:
        p=path_for(project,path,missing=True)
        if p.exists() or not p.parent.is_dir(): raise ValueError('Directory already exists or parent missing')
        p.mkdir(mode=0o700)
        audit('mkdir',project=project,path=path)
    return {'path':path,'created':True}



def git_commit_branch(project: str, branch: str, expected_head: str, message: str, files: list[dict[str,str]]):
    """Create a commit from explicitly hashed text files on a new harness/* branch. No checkout, staging or push."""
    if not re.fullmatch(r'harness/[A-Za-z0-9][A-Za-z0-9_-]{0,79}',branch):
        raise ValueError('Use a fresh harness/<name> branch')
    if not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}',expected_head):
        raise ValueError('Invalid expected HEAD')
    if not message.strip() or len(message)>2000 or '\0' in message:
        raise ValueError('Invalid commit message')
    if not files or len(files)>50: raise ValueError('Select 1–50 files explicitly')
    base=project_root(project)
    gitdir=base/'.git'
    if gitdir.is_symlink() or not gitdir.is_dir() or (gitdir/'objects').is_symlink():
        raise ValueError('Only normal non-symlink Git repositories supported')
    prefix=['/usr/bin/git','--no-optional-locks','--no-replace-objects','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-c','commit.gpgsign=false','-c','core.splitIndex=false','-c','core.sparseCheckout=false','--git-dir='+str(gitdir),'--work-tree='+str(base)]
    ref='refs/heads/'+branch
    with LOCK,tempfile.TemporaryDirectory(prefix='harness-index-') as temporary:
        identity=CONFIG.get('git_identity',{})
        author_name=identity.get('name','WSL Dev Harness')
        author_email=identity.get('email','harness@localhost')
        if not all(isinstance(v,str) and v and not any(c in v for c in '\r\n\0<>') for v in (author_name,author_email)):
            raise ValueError('Invalid configured Git identity')
        env=dict(ENV,GIT_INDEX_FILE=str(Path(temporary)/'index'),GIT_AUTHOR_NAME=author_name,GIT_AUTHOR_EMAIL=author_email,GIT_COMMITTER_NAME=author_name,GIT_COMMITTER_EMAIL=author_email)
        def git(args,data=None):
            result=subprocess.run([*prefix,*args],input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=30)
            if result.returncode:
                raise ValueError('Git operation failed: '+result.stderr.decode('utf-8','replace')[:1000])
            return result.stdout
        head=git(['rev-parse','--verify','HEAD']).decode().strip()
        if head!=expected_head: raise ValueError('HEAD changed; inspect again')
        prepared=[]; seen=set(); total=0
        for item in files:
            relative=item['path']; expected=item['expected_sha256']; action=item.get('action','write')
            if not relative or any(ord(c)<32 for c in relative) or relative.startswith('-') or action not in ('write','delete'):
                raise ValueError('Invalid commit path/action')
            path=path_for(project,relative,missing=True)
            canonical=str(path.relative_to(base))
            if canonical in seen: raise ValueError('Duplicate commit path')
            seen.add(canonical)
            if action=='delete':
                if path.exists() or path.is_symlink(): raise ValueError('Delete commit requires absent source')
                spec=expected_head+':'+canonical
                size=int(git(['cat-file','-s',spec]))
                if size>MAX_FILE: raise ValueError('Deleted blob too large')
                data=git(['cat-file','blob',spec])
                if digest(data)!=expected: raise ValueError('Deleted base blob SHA256 mismatch')
                if b'\0' in data: raise ValueError('Binary deletion not supported')
                data.decode('utf-8')
                prepared.append((canonical,None,None))
            else:
                info=read_file(project,canonical)
                if info['sha256']!=expected: raise ValueError('Source SHA256 mismatch: '+canonical)
                data=info['text'].encode()
                mode='100755' if path.stat().st_mode & stat.S_IXUSR else '100644'
                prepared.append((canonical,data,mode))
                total+=len(data)
                if total>8*MAX_FILE: raise ValueError('Commit size limit')
        git(['read-tree',expected_head])
        for canonical,data,mode in prepared:
            if data is None: git(['update-index','--force-remove','--',canonical])
            else:
                blob=git(['hash-object','-w','--no-filters','--stdin'],data).decode().strip()
                git(['update-index','--add','--cacheinfo',mode,blob,canonical])
        tree=git(['write-tree']).decode().strip()
        if tree==git(['rev-parse',expected_head+'^{tree}']).decode().strip(): raise ValueError('No changes relative to HEAD')
        if git(['rev-parse','--verify','HEAD']).decode().strip()!=expected_head: raise ValueError('HEAD changed during preparation')
        commit=git(['commit-tree',tree,'-p',expected_head,'--no-gpg-sign'],message.encode()).decode().strip()
        # CAS against all-zero old OID: never overwrite an existing ref or touch the checked-out branch.
        git(['update-ref',ref,commit,'0'*len(expected_head)])
        audit('git_commit_branch',project=project,branch=branch,commit=commit,count=len(prepared))
        return {'branch':branch,'commit':commit,'parent':expected_head,'paths':[x[0] for x in prepared],'pushed':False}



def run_terminal(project: str, argv: list[str], timeout_seconds: int = 600, weight: int = 1, cwd: str = '.', rows: int = 24, columns: int = 100):
    """Open a PTY-backed isolated job; use logs, terminal_write, resize or cancel. Do not enter secrets."""
    validate_terminal_size(rows,columns)
    return _enqueue(project,argv,timeout_seconds,weight,cwd=cwd,interactive=True,rows=rows,columns=columns)


def terminal_write(job_id: str, text: str):
    """Send UTF-8 input to an active isolated PTY. Returns bytes accepted; never logs input separately."""
    data=text.encode('utf-8')
    if not data or len(data)>4096: raise ValueError('Input must contain 1–4096 bytes')
    with LOCK:
        if job_id not in TERMINALS: raise ValueError('Terminal is not active')
        try: n=os.write(TERMINALS[job_id],data)
        except BlockingIOError: n=0
    return {'written':n,'remaining':len(data)-n}


def terminal_resize(job_id: str, rows: int, columns: int):
    """Resize an active isolated PTY."""
    validate_terminal_size(rows,columns)
    with LOCK:
        if job_id not in TERMINALS: raise ValueError('Terminal is not active')
        terminal_size(TERMINALS[job_id],rows,columns)
    return {'rows':rows,'columns':columns}



def run_batch(requests: list[dict]):
    """Submit 1–16 independent sandbox jobs after validating every request and checking queue capacity."""
    if not isinstance(requests,list) or not 1<=len(requests)<=16: raise ValueError('Batch requires 1–16 requests')
    prepared=[]
    with LOCK:
        for item in requests:
            if not isinstance(item,dict) or not {'project','argv'}<=item.keys() or set(item)-{'project','argv','timeout_seconds','weight','cwd'}:
                raise ValueError('Invalid batch request fields')
            args=(item['project'],item['argv'],item.get('timeout_seconds',120),item.get('weight',1))
            cwd=item.get('cwd','.')
            if not isinstance(cwd,str): raise ValueError('Invalid cwd')
            validate_job_request(*args,cwd)
            prepared.append((args,cwd))
        active=sum(j['status'] in ('queued','running') for j in JOBS.values())
        if active+len(prepared)>WORKERS*4: raise ValueError('Batch would exceed queue capacity')
        jobs=[]
        for args,cwd in prepared:
            try: jobs.append(_enqueue(*args,cwd=cwd))
            except Exception as exc:
                # Storage/executor errors can interrupt submission after earlier jobs were accepted.
                return {'jobs':jobs,'submitted':len(jobs),'requested':len(prepared),'submission_error':str(exc)[:500]}
        return {'jobs':jobs,'submitted':len(jobs),'requested':len(prepared)}


def wait_jobs(job_ids: list[str], timeout_seconds: int = 10):
    """Wait briefly for a group of jobs; returns all states and pending IDs. Never starts or cancels jobs."""
    if not isinstance(job_ids,list) or not 1<=len(job_ids)<=32 or len(set(job_ids))!=len(job_ids) or type(timeout_seconds) is not int or not 0<=timeout_seconds<=15:
        raise ValueError('Select 1–32 distinct jobs and timeout 0–15 seconds')
    with SCHEDULE:
        deadline=time.monotonic()+timeout_seconds
        while True:
            jobs=[get_job_status(jid) for jid in job_ids]
            pending=[j['id'] for j in jobs if j['status'] not in TERMINAL]
            remaining=deadline-time.monotonic()
            if not pending or remaining<=0:
                return {'jobs':jobs,'pending':pending,'all_terminal':not pending}
            SCHEDULE.wait(timeout=min(remaining,0.5))



def local_build_folder(request_id):
    if not valid_job_id(request_id): raise ValueError('Invalid build request ID')
    base=STATE/'local-builds'
    folder=base/request_id
    if base.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise ValueError('Build request not found')
    return folder


def write_build_record(folder,record):
    fd,name=tempfile.mkstemp(dir=folder,prefix='.record-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            json.dump(record,out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
        os.replace(name,folder/'request.json')
    finally:
        if os.path.exists(name): os.unlink(name)


def read_build_record(request_id):
    folder=local_build_folder(request_id)
    p=folder/'request.json'
    if p.is_symlink() or not p.is_file() or p.stat().st_size>32768:
        raise ValueError('Invalid build record')
    record=json.loads(p.read_text())
    if record.get('id')!=request_id or record.get('project') not in project_names():
        raise ValueError('Invalid build record')
    return folder,record


def docker_build_paths(project,context,dockerfile):
    root=project_root(project)
    base=path_for(project,context)
    path=path_for(project,dockerfile)
    if not base.is_dir() or not path.is_file() or path.stat().st_nlink!=1 or not path.is_relative_to(base):
        raise ValueError('Dockerfile must be a regular file within the selected project context')
    return root,base,path


def request_docker_build(project: str, dockerfile: str, expected_sha256: str, context: str = '.', run_network: bool = False):
    """Create a local approval request for a Docker image build. Never runs Docker or grants network automatically."""
    if type(run_network) is not bool or not re.fullmatch(r'[a-f0-9]{64}',expected_sha256):
        raise ValueError('Invalid Docker build request')
    root,base,path=docker_build_paths(project,context,dockerfile)
    info=read_file(project,str(path.relative_to(root)))
    if info['sha256']!=expected_sha256: raise ValueError('Dockerfile SHA256 mismatch')
    with LOCK:
        parent=STATE/'local-builds'
        parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if parent.is_symlink(): raise ValueError('Invalid local build storage')
        pending=0
        for existing in parent.glob('*/request.json'):
            if existing.is_symlink(): continue
            try:
                if json.loads(existing.read_text()).get('status') in ('awaiting_approval','running'): pending+=1
            except (OSError,ValueError): continue
        if pending>=16: raise ValueError('Too many pending local build requests')
        rid=uuid.uuid4().hex
        folder=parent/rid;folder.mkdir(mode=0o700)
        record={'id':rid,'project':project,'context':str(base.relative_to(root)),'dockerfile':str(path.relative_to(root)),
                'dockerfile_sha256':expected_sha256,'run_network':run_network,'status':'awaiting_approval','created_at':time.time()}
        write_build_record(folder,record)
        audit('docker_build_requested',id=rid,project=project,run_network=run_network)
    return {**record,'approval':'Run local-docker-build.py with this request ID in the operator terminal; no automatic execution'}


def get_docker_build_status(request_id: str, offset: int = 0, limit: int = 8000):
    """Read the status and bounded build log of a locally approved Docker request."""
    folder,record=read_build_record(request_id)
    log=folder/'output.log'
    output='';next_offset=0
    if log.is_file() and not log.is_symlink():
        with log.open('rb') as f:
            f.seek(max(0,offset)); output=f.read(min(max(1,limit),65536)).decode('utf-8','replace');next_offset=f.tell()
    return {'request':record,'output':output,'next_offset':next_offset}


def fingerprint_context(base):
    h=hashlib.sha256();count=0
    for directory,dirs,files in os.walk(base,followlinks=False):
        dirs.sort()
        if any((Path(directory)/name).is_symlink() for name in dirs): raise ValueError('Symlink in staged context')
        for name in sorted(files):
            p=Path(directory)/name
            st=p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1: raise ValueError('Non-regular staged file')
            with p.open('rb') as f: sha=hashlib.file_digest(f,'sha256').hexdigest()
            item=[p.relative_to(base).as_posix(),sha,stat.S_IMODE(st.st_mode)]
            h.update(json.dumps(item,ensure_ascii=True,separators=(',',':')).encode()+b'\n');count+=1
    return h.hexdigest(),count


class DockerPreflightError(RuntimeError):
    """An expected local Docker prerequisite is missing or unusable."""


def check_docker_buildx(docker,socket,isolated_config,env):
    cmd=[docker,'--host','unix://'+str(socket),'--config',str(isolated_config),'buildx','version']
    try:
        result=subprocess.run(cmd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,timeout=15)
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise DockerPreflightError('Buildx preflight failed: '+str(exc)) from exc
    if result.returncode:
        detail=result.stdout.decode('utf-8','replace')[:2000].strip()
        raise DockerPreflightError(
            'Buildx is unavailable in the isolated Docker config. Install a system-wide Buildx plugin '
            '(Ubuntu docker.io: docker-buildx; Docker CE: docker-buildx-plugin). '
            'No build was started and no approval is needed yet.\n'+detail)
    return result.stdout.decode('utf-8','replace').strip()[:500]


def check_docker_daemon(docker,socket,isolated_config,env):
    """Check actual daemon reachability before requesting build approval."""
    cmd=[docker,'--host','unix://'+str(socket),'--config',str(isolated_config),
         'version','--format','{{.Server.Version}}']
    try:
        result=subprocess.run(cmd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,timeout=15)
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise DockerPreflightError('Docker daemon preflight failed: '+str(exc)) from exc
    detail=result.stdout.decode('utf-8','replace').strip()[:2000]
    if result.returncode or not detail:
        raise DockerPreflightError('Docker daemon is not usable with the selected local socket: '
                                  +str(socket)+'; exit='+str(result.returncode)+'\n'+detail)
    return detail


def execute_local_docker_build(request_id,approve):
    """LOCAL OPERATOR ONLY. Not registered as an MCP tool. One approval of one staged context."""
    folder,record=read_build_record(request_id)
    with (folder/'operator.lock').open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        folder,record=read_build_record(request_id)
        if record['status']!='awaiting_approval': raise ValueError('Build request is not pending')
        root,context,dockerfile=docker_build_paths(record['project'],record['context'],record['dockerfile'])
        if read_file(record['project'],record['dockerfile'])['sha256']!=record['dockerfile_sha256']:
            raise ValueError('Dockerfile changed since request; submit a new request')
        docker=shutil.which('docker')
        if not docker: raise DockerPreflightError('Docker CLI not available')
        sockets=[Path('/run/user')/str(os.getuid())/'docker.sock',Path('/var/run/docker.sock')]
        socket=next((p for p in sockets if p.exists() and p.is_socket()),None)
        if socket is None: raise DockerPreflightError('No local Docker socket; start a trusted local Docker engine')
        with tempfile.TemporaryDirectory(prefix='docker-context-',dir=folder) as temporary:
            stage=Path(temporary)/'context'
            snapshot(context,stage,PROJECT_CONFIG.get(record['project'],{}).get('snapshot_exclude',[]) if context==root else [])
            local_file=stage/dockerfile.relative_to(context)
            if not local_file.is_file() or digest(local_file.read_bytes())!=record['dockerfile_sha256']:
                raise ValueError('Dockerfile missing or changed in staged context')
            fingerprint,count=fingerprint_context(stage)
            tag='harness/'+re.sub(r'[^a-z0-9._-]','-',record['project'].lower()).strip('._-')+':'+request_id[:12]
            isolated_config=Path(temporary)/'docker-config';isolated_config.mkdir(mode=0o700)
            env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':temporary,'LANG':'C.UTF-8','DOCKER_BUILDKIT':'1'}
            buildx_version=check_docker_buildx(docker,socket,isolated_config,env)
            daemon_version=check_docker_daemon(docker,socket,isolated_config,env)
            network='default' if record['run_network'] else 'none'
            summary={**record,'context_sha256':fingerprint,'file_count':count,'staged_context':str(stage),'tag':tag,'run_network_mode':network,'socket':str(socket),'buildx_version':buildx_version,'daemon_version':daemon_version}
            if not approve(summary):
                record.update(status='cancelled',finished_at=time.time(),reason='Local operator approval not granted; Docker not started')
                write_build_record(folder,record)
                return record
            if fingerprint_context(stage)!=(fingerprint,count):
                raise ValueError('Staged context changed after review; no build executed')
            record.update(status='running',started_at=time.time(),context_sha256=fingerprint,file_count=count,tag=tag)
            write_build_record(folder,record)
            cmd=[docker,'--host','unix://'+str(socket),'--config',str(isolated_config),'build','--progress=plain','--network',network,'--pull=false','--file',str(local_file),'--tag',tag,str(stage)]
            proc=None
            try:
                with (folder/'output.log').open('wb') as log:
                    proc=subprocess.Popen(cmd,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
                    deadline=time.monotonic()+1800
                    reason=None
                    while proc.poll() is None:
                        if time.monotonic()>=deadline: reason='timeout'
                        elif log.tell()>MAX_LOG or (folder/'output.log').stat().st_size>MAX_LOG: reason='log_limit'
                        if reason: stop_process(proc);break
                        time.sleep(.25)
                    rc=proc.wait()
                    record.update(status=reason or ('succeeded' if rc==0 else 'failed'),exit_code=rc)
                    record['log_bytes']=(folder/'output.log').stat().st_size
                    if record['status']!='succeeded' and not record['log_bytes']:
                        log.write(('Docker exited without emitting output; exit_code='+str(rc)+'\n').encode());log.flush()
            except BaseException as exc:
                if proc is not None: stop_process(proc)
                record.update(status='failed',error=type(exc).__name__)
                raise
            finally:
                record['finished_at']=time.time()
                write_build_record(folder,record)
                audit('local_docker_build_finished',id=request_id,status=record['status'])
    return record


# Stable capability API: new bounded capabilities are registered here without changing
# the MCP tool schema. No arbitrary Python dispatch, imports, or host commands.
WORKFLOW_THREADS={}
WORKFLOW_TERMINAL={'succeeded','failed','cancelled','interrupted'}
WORKFLOW_LIMIT=4


def workflow_path(workflow_id):
    if not valid_job_id(workflow_id):raise ValueError('Invalid workflow ID')
    base=STATE/'workflows'
    if base.is_symlink():raise ValueError('Unsafe workflow directory')
    return base/(workflow_id+'.json')


def workflow_save(record):
    p=workflow_path(record['id']);p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if p.is_symlink():raise ValueError('Unsafe workflow record')
    fd,tmp=tempfile.mkstemp(prefix='.workflow-',dir=p.parent)
    try:
        with os.fdopen(fd,'w') as out:
            json.dump(record,out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def workflow_get(workflow_id: str):
    p=workflow_path(workflow_id)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>1_000_000:raise ValueError('Unknown workflow')
    value=json.loads(p.read_text())
    if value.get('id')!=workflow_id:raise ValueError('Invalid workflow')
    project_root(value['project'])
    return value


def workflow_list(project: str = '',limit: int = 30):
    if project:project_root(project)
    if type(limit) is not int or not 1<=limit<=100:raise ValueError('Workflow list limit 1–100')
    directory=STATE/'workflows'
    if not directory.is_dir():return []
    result=[]
    for p in sorted(directory.glob('*.json'),key=lambda x:x.stat().st_mtime,reverse=True)[:256]:
        try:r=workflow_get(p.stem)
        except (ValueError,OSError,KeyError):continue
        if not project or r['project']==project:result.append(r)
        if len(result)>=limit:break
    return result


def workflow_plan(project,steps):
    project_root(project)
    if not isinstance(steps,list) or not 1<=len(steps)<=24:raise ValueError('Workflow requires 1–24 steps')
    result=[];ids=set()
    for step in steps:
        if not isinstance(step,dict) or set(step)-{'id','commands','depends_on','cwd','timeout_seconds','weight'} or not {'id','commands'}<=step.keys():
            raise ValueError('Invalid workflow step fields')
        name=step['id'];deps=step.get('depends_on',[]);commands=step['commands']
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) or name in ids:
            raise ValueError('Invalid or duplicate workflow step ID')
        if not isinstance(deps,list) or any(not isinstance(d,str) or d not in ids for d in deps) or len(deps)!=len(set(deps)):
            raise ValueError('Dependencies must reference earlier distinct steps')
        if not isinstance(commands,list) or not 1<=len(commands)<=20 or len(json.dumps(commands))>8192:
            raise ValueError('Invalid workflow command pipeline')
        cwd=step.get('cwd','.');timeout=step.get('timeout_seconds',300);weight=step.get('weight',1)
        if not isinstance(cwd,str):raise ValueError('Invalid workflow cwd')
        for cmd in commands:validate_job_request(project,cmd,timeout,weight,cwd)
        ids.add(name)
        result.append({'id':name,'commands':commands,'depends_on':deps,'cwd':cwd,'timeout_seconds':timeout,'weight':weight,
                       'status':'pending','job_id':None})
    return result


def workflow_tick(workflow_id):
    """Drive a persisted command DAG. Each step is an independent disposable pipeline."""
    with LOCK:
        record=workflow_get(workflow_id)
        if record['status'] in WORKFLOW_TERMINAL:return record
        by_id={step['id']:step for step in record['steps']}
        changed=False
        for step in record['steps']:
            if step['status']=='submitted':
                try:job=get_job_status(step['job_id'])
                except ValueError:
                    step.update(status='interrupted',reason='Recorded job missing');changed=True;continue
                if job['status'] in TERMINAL:
                    step.update(status=job['status'],exit_code=job.get('exit_code'),finished_at=job.get('finished_at'))
                    changed=True
            if step['status']=='submitting':
                # A crash between submission and persisting job ID is ambiguous. Never replay.
                step.update(status='interrupted',reason='Submission outcome unknown');changed=True
        cancelling=record.get('cancel_requested',False)
        for step in record['steps']:
            if cancelling:
                if step['status']=='submitted':
                    cancel_job(step['job_id'])
                elif step['status']=='pending':step['status']='cancelled';changed=True
                continue
            if step['status']!='pending':continue
            dependencies=[by_id[x]['status'] for x in step['depends_on']]
            if any(x not in ('pending','submitted','succeeded') for x in dependencies):
                step.update(status='blocked',reason='Dependency did not succeed');changed=True;continue
            if any(x!='succeeded' for x in dependencies):continue
            if (STATE/'deployment-drain.json').exists():continue
            if sum(j['status'] in ('queued','running') for j in JOBS.values())>=WORKERS*4:break
            step['status']='submitting';workflow_save(record)
            try:
                job=run_pipeline(record['project'],step['commands'],step['timeout_seconds'],step['weight'],step['cwd'])
            except ValueError as exc:
                # Admission can close between checks. This is safe only when no job was accepted.
                if str(exc) in ('Queue full','Deployment draining; new jobs temporarily paused'):
                    step['status']='pending';workflow_save(record);break
                step.update(status='failed',reason=str(exc)[:500]);changed=True;continue
            except Exception as exc:
                step.update(status='interrupted',reason=type(exc).__name__);changed=True;continue
            step.update(status='submitted',job_id=job['id']);workflow_save(record);changed=True
        states=[step['status'] for step in record['steps']]
        if all(x not in ('pending','submitted','submitting') for x in states):
            record['status']='cancelled' if cancelling else ('succeeded' if all(x=='succeeded' for x in states) else 'failed')
            record['finished_at']=time.time();changed=True
        if changed:record['updated_at']=time.time();workflow_save(record)
        return record


def workflow_worker(workflow_id):
    try:
        while workflow_tick(workflow_id)['status'] not in WORKFLOW_TERMINAL:
            time.sleep(.5)
    except Exception as exc:
        with LOCK:
            try:
                record=workflow_get(workflow_id)
                record.update(status='interrupted',reason=type(exc).__name__,finished_at=time.time())
                workflow_save(record)
            except (OSError,ValueError,KeyError):pass
    finally:
        with LOCK:WORKFLOW_THREADS.pop(workflow_id,None)


def workflow_start(project: str,goal: str,steps: list[dict]):
    if not isinstance(goal,str) or not goal.strip() or len(goal)>2000:raise ValueError('Invalid workflow goal')
    plan=workflow_plan(project,steps)
    with LOCK:
        if len(WORKFLOW_THREADS)>=WORKFLOW_LIMIT:raise ValueError('Workflow concurrency limit reached')
        if (STATE/'deployment-drain.json').exists():raise ValueError('Deployment draining')
        if len(list((STATE/'workflows').glob('*.json')))>=256:raise ValueError('Workflow retention limit reached')
        record={'id':uuid.uuid4().hex,'project':project,'goal':goal,'created_at':time.time(),'status':'running','steps':plan,
                'cancel_requested':False,'model_reasoning':False,'snapshot_policy':'independent step snapshots; dependent files need one pipeline'}
        workflow_save(record)
        thread=threading.Thread(target=workflow_worker,args=(record['id'],),daemon=True,name='workflow-'+record['id'][:8])
        WORKFLOW_THREADS[record['id']]=thread;thread.start()
        return record


def workflow_cancel(workflow_id: str):
    with LOCK:
        record=workflow_get(workflow_id)
        if record['status'] in WORKFLOW_TERMINAL:return record
        record['cancel_requested']=True;workflow_save(record)
        return record


def recover_workflows():
    """Preserve evidence on server restart. Never implicitly replay incomplete commands."""
    for path in sorted((STATE/'workflows').glob('*.json'))[:256]:
        try:record=workflow_get(path.stem)
        except (OSError,ValueError,KeyError):continue
        if record['status']=='running':
            for step in record['steps']:
                if step['status']=='submitted':
                    try:job=get_job_status(step['job_id'])
                    except ValueError:job={'status':'interrupted'}
                    step.update(status=job['status'] if job['status'] in TERMINAL else 'interrupted',
                                exit_code=job.get('exit_code'))
                elif step['status']=='submitting':step['status']='interrupted'
            record.update(status='interrupted',reason='MCP server restarted; incomplete commands not replayed',finished_at=time.time())
            workflow_save(record)


def runtime_inventory(project: str):
    project_root(project)
    try:
        _,_,tools=runtime_profile_args(project)
        return {'project':project,'profiles':sorted(runtime_profiles(project)),'executables':tools,'error':None}
    except (OSError,ValueError) as exc:return {'project':project,'profiles':[],'executables':[],'error':str(exc)}


def capability_registry():
    # Stable namespace, curated typed functions. Only explicitly registered functions can run.
    return {
        'workspace.create':create_project,'workspace.profile':project_profile,'workspace.list':list_projects,
        'runtime.inventory':runtime_inventory,'runtime.action':run_project_action,
        'dependency.request':request_dependency_bundle,'dependency.status':get_dependency_bundle_status,
        'dependency.run':run_with_dependencies,
        'workflow.start':workflow_start,'workflow.status':workflow_get,'workflow.list':workflow_list,'workflow.cancel':workflow_cancel,
        'task.create':create_task,'task.status':get_task,'task.update':update_task,
        'web.check':run_web_check,'deployment.request':request_deployment,'deployment.status':get_deployment_status,
        'job.run':run_command,'job.pipeline':run_pipeline,'job.batch':run_batch,'job.status':get_job_status,'job.logs':get_job_logs,
        'job.wait':wait_jobs,'job.cancel':cancel_job,'job.continue':continue_job,
        'file.list':list_files,'file.read':read_file,'file.write':write_file,'file.search':search_code,
        'file.apply':apply_changes,'file.mkdir':make_directory,'file.delete':delete_file,'file.move':move_file,
        'job.file':read_job_file,'job.apply':apply_job_changes,'git.inspect':git_inspect,'git.commit':git_commit_branch,
        'artifact.inspect':inspect_artifact,'artifact.export':export_artifact,
        'docker.request':request_docker_build,'docker.status':get_docker_build_status,
        'terminal.run':run_terminal,'terminal.write':terminal_write,'terminal.resize':terminal_resize
    }


def capability_type_schema(annotation):
    from typing import get_origin,get_args
    origin=get_origin(annotation)
    if annotation in (str,int,bool,float):
        return {'type':{str:'string',int:'integer',bool:'boolean',float:'number'}[annotation]}
    if annotation is list or origin is list:
        args=get_args(annotation)
        return {'type':'array','items':capability_type_schema(args[0]) if args else {}}
    if annotation is dict or origin is dict:
        args=get_args(annotation)
        if args and args[0] is not str:raise TypeError('Only string object keys supported')
        return {'type':'object','additionalProperties':capability_type_schema(args[1]) if args else True}
    raise TypeError('Unsupported capability annotation: '+str(annotation))


def capability_input_schema(fn):
    import inspect
    parameters=inspect.signature(fn).parameters
    return {'type':'object','properties':{name:capability_type_schema(p.annotation) for name,p in parameters.items()},
            'required':[name for name,p in parameters.items() if p.default is inspect.Parameter.empty],
            'additionalProperties':False}


def validate_capability_value(value,schema,path):
    if not schema or schema is True:return
    t=schema.get('type')
    if t=='string' and type(value) is not str or t=='integer' and type(value) is not int or t=='boolean' and type(value) is not bool or t=='number' and type(value) not in (int,float):
        raise ValueError('Invalid argument type: '+path)
    if t=='array':
        if type(value) is not list:raise ValueError('Invalid array: '+path)
        for i,v in enumerate(value):validate_capability_value(v,schema['items'],path+'['+str(i)+']')
    if t=='object':
        if type(value) is not dict or any(type(k) is not str for k in value):raise ValueError('Invalid object: '+path)
        properties=schema.get('properties',{})
        if any(k not in value for k in schema.get('required',[])):raise ValueError('Missing required arguments: '+path)
        for key,v in value.items():
            child=properties.get(key,schema.get('additionalProperties',True))
            if child is False:raise ValueError('Unknown argument: '+path+'.'+key)
            validate_capability_value(v,child,path+'.'+key)


def capability_catalog():
    """Discover names and typed arguments without requiring MCP schema changes."""
    import inspect
    result=[]
    for name,fn in sorted(capability_registry().items()):
        result.append({'name':name,'signature':str(inspect.signature(fn)),'input_schema':capability_input_schema(fn),
                       'description':(inspect.getdoc(fn) or '').split('\n')[0]})
    return {'contract_version':1,'capabilities':result,'execution':'existing scoped primitives; no new host authority'}


def invoke_capability(name: str, arguments: dict):
    """Invoke an explicitly registered capability with named arguments; no arbitrary dispatch."""
    import inspect
    if not isinstance(name,str) or not isinstance(arguments,dict) or len(json.dumps(arguments,ensure_ascii=False))>1_200_000:
        raise ValueError('Invalid capability request')
    fn=capability_registry().get(name)
    if fn is None:raise ValueError('Unknown capability; call capability_catalog')
    validate_capability_value(arguments,capability_input_schema(fn),'arguments')
    try:bound=inspect.signature(fn).bind(**arguments)
    except TypeError as exc:raise ValueError('Capability argument mismatch: '+str(exc)) from exc
    return fn(*bound.args,**bound.kwargs)


if __name__ == '__main__':
    recover_projects()
    recover_jobs()
    recover_workflows()
    from mcp.server.fastmcp import FastMCP
    port=int(os.environ.get('DEV_HARNESS_PORT','8769'))
    if not 1024<=port<=65535:raise ValueError('Invalid local MCP port')
    mcp = FastMCP('WSL Dev Harness', host='127.0.0.1', port=port, stateless_http=True, json_response=True)
    for tool in (server_info,list_projects,list_files,read_file,write_file,git_inspect,run_command,get_job_status,get_job_logs,cancel_job,delete_file,move_file,inspect_artifact,export_artifact,search_code,apply_changes,run_pipeline,continue_job,list_jobs,read_job_file,apply_job_changes,make_directory,git_commit_branch,run_terminal,terminal_write,terminal_resize,run_batch,wait_jobs,request_docker_build,get_docker_build_status,create_project,project_profile,run_project_action,create_task,get_task,update_task,run_web_check,run_with_dependencies,request_dependency_bundle,get_dependency_bundle_status,request_deployment,get_deployment_status,capability_catalog,invoke_capability):
        mcp.tool()(tool)
    mcp.run(transport='streamable-http')
