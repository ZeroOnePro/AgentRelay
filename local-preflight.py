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
import time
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


def approve_source(config,project,relative,expected,legacy=False):
    import server
    eligible=server.reviewed_java_path if legacy else server.reviewed_source_path
    if not eligible(relative):
        raise ValueError('Not an eligible source filename false positive')
    c=json.loads(config.read_text())
    if project not in c.get('projects',{}):raise ValueError('Project not allowlisted')
    root=Path(c['workspace']).expanduser()/project
    p=root/relative
    if any(part.is_symlink() for part in (p,*p.parents)):
        raise ValueError('Symlinks not permitted')
    st=p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>server.MAX_FILE:
        raise ValueError('Expected a small regular source file')
    data=p.read_bytes()
    if b'\0' in data or server.digest(data)!=expected:raise ValueError('Reviewed source hash mismatch')
    data.decode('utf-8')
    key='reviewed_java_sources' if legacy else 'reviewed_sources'
    c['projects'][project].setdefault(key,{})[relative]=expected
    atomic_json(config,c)
    return p


def approve_java_source(config,project,relative,expected):
    return approve_source(config,project,relative,expected,legacy=True)


def register_runtime_profile(project,name,spec_path):
    """Register an already operator-prepared toolchain in the dedicated staging tree."""
    import server
    server.recover_projects()
    identity=server.dynamic_identity(server.project_root(project))
    source=regular_input(spec_path)
    if source.stat().st_size>65536:raise ValueError('Profile JSON too large')
    spec=json.loads(source.read_text())
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) or not server.allowed(name):
        raise ValueError('Invalid runtime profile name')
    folder=server.STATE/'runtime-profiles';path=folder/(project+'.json')
    if folder.is_symlink() or path.is_symlink():raise ValueError('Unsafe runtime record')
    old=json.loads(path.read_text()) if path.exists() else {'project':project,'identity':identity,'profiles':{}}
    if old.get('project')!=project or old.get('identity')!=identity:raise ValueError('Project identity changed')
    if name in old['profiles']:raise ValueError('Profile already registered; use a new versioned name')
    candidate={**old['profiles'],name:spec}
    existing=server.runtime_profiles(project)
    if name in existing:raise ValueError('Profile name already active')
    # Validate the merged declaration before publication. No executable is run.
    server.runtime_profile_args(project,{**existing,name:spec})
    atomic_json(path,{'project':project,'identity':identity,'profiles':candidate})
    return {'project':project,'profile':name,'registered':True,'restart_required':False}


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


TOOLCHAINS={
    'python':('python3','python3-venv','python3-pip'),
    'javascript':('nodejs','npm'),
    'native':('build-essential','cmake','ninja-build','pkg-config'),
    'rust':('rustc','cargo'),
    'go':('golang-go',),
    'java':('default-jdk','maven'),
    'ruby':('ruby','ruby-bundler'),
    'lua':('lua5.1',),
}


def register_existing(config,project):
    """Local operator explicitly adopts one existing project, never recursively discovers it."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',project) or not allowed_name(project):
        raise ValueError('Invalid project name')
    c=json.loads(config.read_text());root=Path(c['workspace']).expanduser().resolve()
    p=root/project
    if p.is_symlink() or not p.is_dir() or p.resolve().parent!=root:
        raise ValueError('Existing project must be a direct, non-symlink workspace child')
    c.setdefault('projects',{}).setdefault(project,{'snapshot_exclude':[]})
    atomic_json(config,c)
    return p


def clone_github(config,repository,project):
    """Local, explicit public GitHub clone; no credentials, submodules or hooks."""
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository) or any(x in ('.','..') for x in repository.split('/')):
        raise ValueError('Expected GitHub owner/repository')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',project) or not allowed_name(project):
        raise ValueError('Invalid new project name')
    c=json.loads(config.read_text());root=Path(c['workspace']).expanduser().resolve()
    dest=root/project
    if dest.exists() or dest.is_symlink() or project in c.get('projects',{}):raise ValueError('Destination already exists')
    with tempfile.TemporaryDirectory(prefix='harness-git-home-') as tmp:
        env=dict(SAFE_ENV,HOME=tmp,GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',GIT_TERMINAL_PROMPT='0')
        subprocess.run(['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','credential.helper=','clone',
                        '--no-recurse-submodules','--no-tags','--template=','--','https://github.com/'+repository+'.git',str(dest)],
                       env=env,check=True,timeout=300)
    return register_existing(config,project)


def publish_new_github(config,project,branch,expected_commit,repository):
    """Explicit local publication of one exact commit to a NEW private GitHub repository."""
    import server
    server.recover_projects()
    path=server.project_root(project)
    if not re.fullmatch(r'harness/[A-Za-z0-9][A-Za-z0-9_-]{0,79}',branch) or not re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}',expected_commit):
        raise ValueError('Expected a reviewed harness/* branch and exact commit hash')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository) or any(x in ('.','..') for x in repository.split('/')):
        raise ValueError('Expected GitHub owner/repository')
    git=['/usr/bin/git','-c','core.hooksPath=/dev/null','-C',str(path)]
    actual=subprocess.check_output([*git,'rev-parse','--verify','refs/heads/'+branch],
                                   text=True,env=server.ENV,timeout=20).strip()
    if actual!=expected_commit:raise ValueError('Branch changed since review; no repository created')
    gh=shutil.which('gh')
    if not gh:raise ValueError('Install and authenticate GitHub CLI locally first')
    print('Creating NEW PRIVATE GitHub repository:',repository,'from exact commit:',expected_commit,flush=True)
    subprocess.run([gh,'repo','create',repository,'--private'],check=True,timeout=120)
    try:
        remote=json.loads(subprocess.check_output([gh,'repo','view',repository,'--json','nameWithOwner,visibility'],text=True,timeout=30))
        if remote.get('nameWithOwner','').lower()!=repository.lower() or remote.get('visibility')!='PRIVATE':
            raise ValueError('New remote identity or privacy mismatch')
        subprocess.run([*git,'push','--porcelain','https://github.com/'+repository+'.git',
                        expected_commit+':refs/heads/main'],check=True,timeout=180)
    except BaseException:
        print('Repository may already have been created; no automatic deletion or force-push performed.',file=sys.stderr)
        raise
    print('Published exact commit to new private repository:',repository,flush=True)
    return repository


def validate_npm_lock(package,lock):
    """Limit the network fetch to integrity-pinned npm registry packages, no Git/file/workspace dependencies."""
    from urllib.parse import urlsplit
    if not isinstance(package,dict) or not isinstance(lock,dict) or lock.get('lockfileVersion') not in (2,3):
        raise ValueError('npm lockfile v2/v3 required')
    packages=lock.get('packages')
    if not isinstance(packages,dict) or '' not in packages or len(packages)>10000 or package.get('workspaces'):
        raise ValueError('Expected a bounded non-workspace npm lockfile')
    def validate_specs(obj):
        for field in ('dependencies','devDependencies','optionalDependencies','peerDependencies'):
            specs=obj.get(field,{})
            if not isinstance(specs,dict):raise ValueError('Invalid npm dependency map')
            for name,spec in specs.items():
                if not isinstance(spec,str) or not re.fullmatch(r'[0-9A-Za-z*^~<>=|.+ -]+',spec) or spec.startswith('.'):
                    raise ValueError('Non-registry npm dependency spec: '+name)
        if obj.get('overrides'):raise ValueError('npm overrides require separate review')
    validate_specs(package)
    for key,item in packages.items():
        if not isinstance(item,dict):raise ValueError('Invalid npm lock entry')
        validate_specs(item)
        if key=='':continue
        if not key.startswith('node_modules/') or '..' in Path(key).parts or item.get('link'):
            raise ValueError('Local, linked or workspace package not supported')
        # npm v3 records bundled children without their own tarball URL/hash.
        # Permit only a direct declared bundle member of a separately pinned
        # registry archive. The archive SHA512 covers the bundled bytes.
        if item.get('inBundle') is True:
            parent, separator, name = key.rpartition('/node_modules/')
            owner = packages.get(parent)
            if (lock['lockfileVersion'] != 3 or not separator or not isinstance(owner,dict)
                    or owner.get('inBundle') or owner.get('link')
                    or not re.fullmatch(r'(?:@[a-z0-9_.-]+/)?[a-z0-9_.-]+',name)
                    or not isinstance(owner.get('bundleDependencies'),list)
                    or name not in owner['bundleDependencies']
                    or name not in owner.get('dependencies',{})
                    or 'resolved' in item or 'integrity' in item
                    or not isinstance(item.get('version'),str)
                    or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?',item['version'])):
                raise ValueError('Unverified npm bundled package: '+key)
            # Every owner is independently validated by this same loop.
            continue
        resolved=item.get('resolved','')
        u=urlsplit(resolved)
        if u.scheme!='https' or u.netloc!='registry.npmjs.org' or not u.path.startswith('/') or u.query or u.fragment:
            raise ValueError('Only npm registry HTTPS tarballs are allowed: '+key)
        if not isinstance(item.get('integrity'),str) or not re.fullmatch(r'sha512-[A-Za-z0-9+/]+={0,2}',item['integrity']):
            raise ValueError('SHA512 integrity required: '+key)
    # v2 may contain a duplicate legacy dependency tree. Reject inconsistent
    # or unreviewed URLs there rather than allowing npm to interpret them.
    def validate_legacy(tree,depth=0):
        if not isinstance(tree,dict) or depth>30:raise ValueError('Invalid legacy npm lock tree')
        for name,item in tree.items():
            if not isinstance(item,dict):raise ValueError('Invalid legacy npm entry')
            resolved=item.get('resolved')
            if resolved:
                u=urlsplit(resolved)
                if u.scheme!='https' or u.netloc!='registry.npmjs.org' or u.query or u.fragment:
                    raise ValueError('Unreviewed legacy npm URL: '+name)
                if not re.fullmatch(r'sha512-[A-Za-z0-9+/]+={0,2}',item.get('integrity','')):
                    raise ValueError('Unpinned legacy npm dependency: '+name)
            if 'dependencies' in item:validate_legacy(item['dependencies'],depth+1)
    if 'dependencies' in lock:validate_legacy(lock['dependencies'])
    return len(packages)-1


def npm_native_entries(lock,system='linux',arch=None,libc=None):
    import platform
    arch=arch or {'x86_64':'x64','aarch64':'arm64'}.get(platform.machine())
    libc=libc or ('glibc' if platform.libc_ver()[0]=='glibc' else 'musl')
    if arch not in ('x64','arm64'):raise ValueError('Unsupported npm native architecture')
    result=[]
    for name,item in lock['packages'].items():
        if not name or item.get('inBundle') or not any(k in item for k in ('os','cpu','libc')):continue
        def accepts(values,value):
            return not values or ('!'+value not in values and
                (not any(not v.startswith('!') for v in values) or value in values))
        if all(accepts(item.get(k,[]),v) for k,v in [('os',system),('cpu',arch),('libc',libc)]):
            # Many native lock entries omit libc; platform-specific names still identify ABI.
            if name.endswith('-musl') and libc!='musl' or name.endswith('-gnu') and libc!='glibc':continue
            result.append((name,item))
    return result


def verify_npm_cached_integrity(cache,integrity):
    import base64
    raw=base64.b64decode(integrity.removeprefix('sha512-'),validate=True)
    if len(raw)!=64:raise ValueError('Invalid npm SHA512 digest')
    h=raw.hex()
    path=cache/'_cacache'/'content-v2'/'sha512'/h[:2]/h[2:4]/h[4:]
    if path.is_symlink() or not path.is_file():raise ValueError('Native npm tarball absent from cache')
    with path.open('rb') as stream:
        if hashlib.file_digest(stream,'sha512').digest()!=raw:raise ValueError('Native npm tarball integrity mismatch')


def prepare_npm_bundle(package_path,lock_path,output,expected_lock_hash):
    package_path=regular_input(package_path);lock_path=regular_input(lock_path)
    output=Path(output).expanduser().absolute()
    if output.suffix!='.zip' or output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('Choose a new .zip output in an existing directory')
    if max(package_path.stat().st_size,lock_path.stat().st_size)>16_000_000:raise ValueError('npm manifest too large')
    package_bytes=package_path.read_bytes();lock_bytes=lock_path.read_bytes()
    if hashlib.sha256(lock_bytes).hexdigest()!=expected_lock_hash:raise ValueError('Reviewed npm lock hash mismatch')
    parsed_lock=json.loads(lock_bytes)
    count=validate_npm_lock(json.loads(package_bytes),parsed_lock)
    native=npm_native_entries(parsed_lock)
    with tempfile.TemporaryDirectory(prefix='harness-npm-bundle-') as tmp:
        root=Path(tmp);project=root/'project';project.mkdir();cache=root/'cache';cache.mkdir()
        (project/'package.json').write_bytes(package_bytes);(project/'package-lock.json').write_bytes(lock_bytes)
        # npm rejects loading one path as both the user and global config.
        # Isolate each with a different empty file instead of sharing /dev/null.
        user_config=root/'user.npmrc';global_config=root/'global.npmrc'
        user_config.touch(mode=0o600);global_config.touch(mode=0o600)
        env=dict(SAFE_ENV,HOME=tmp,NPM_CONFIG_USERCONFIG=str(user_config),NPM_CONFIG_GLOBALCONFIG=str(global_config))
        cmd=['/usr/bin/npm','ci','--include=optional','--ignore-scripts','--no-audit','--no-fund','--registry=https://registry.npmjs.org/',
             '--cache',str(cache),'--userconfig='+str(user_config),'--globalconfig='+str(global_config)]
        print('Fetching reviewed npm lock:',count,'packages; lifecycle scripts disabled',flush=True)
        # Explicitly cache native tarballs even when host npm silently omits optional packages.
        for name,item in native:
            try:verify_npm_cached_integrity(cache,item['integrity'])
            except ValueError:
                subprocess.run(['/usr/bin/npm','cache','add',item['resolved'],*cmd[2:]],
                               cwd=project,env=env,check=True,timeout=120)
                verify_npm_cached_integrity(cache,item['integrity'])
        subprocess.run(cmd,cwd=project,env=env,check=True,timeout=900)
        # A clean offline install must work from the exact bundle that will enter the sandbox.
        shutil.rmtree(project/'node_modules',ignore_errors=True)
        subprocess.run([*cmd,'--offline'],cwd=project,env=env,check=True,timeout=900)
        for name,item in native:
            verify_npm_cached_integrity(cache,item['integrity'])
            parent=project/Path(name).parent
            # Nested packages whose owning dependency was not installed are not required.
            if (parent.is_dir() or '/node_modules/' not in name) and not (project/name/'package.json').is_file():
                raise ValueError('Native npm dependency missing after offline install: '+name)
        files=[]
        if (cache/'_cacache').is_dir():
            for p in sorted((cache/'_cacache').rglob('*')):
                if p.is_symlink():raise ValueError('Unexpected symlink in npm cache')
                if p.is_file():
                    if p.stat().st_nlink!=1:raise ValueError('Unexpected hard link in npm cache')
                    files.append(p)
        if len(files)>60000 or sum(p.stat().st_size for p in files)>1_000_000_000:
            raise ValueError('npm cache exceeds bundle limit')
        with output.open('xb') as stream:
            with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED) as z:
                z.writestr('package.json',package_bytes);z.writestr('package-lock.json',lock_bytes)
                for p in files:z.write(p,'cache/'+p.relative_to(cache).as_posix())
    print('npm offline bundle:',output)
    print('SHA256:',sha(output))
    return output


def set_dependency_auto_scope(project,manager,directory,enabled=True):
    import server
    if project not in server.PROJECT_CONFIG or manager not in ('npm','pip'):
        raise ValueError('An existing locally configured project and npm/pip are required')
    if Path(directory).as_posix()!=directory or not server.path_for(project,directory).is_dir():
        raise ValueError('Canonical project-relative directory required')
    path=server.STATE/'dependency-auto-policy.json'
    if path.exists():
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size>32768:
            raise ValueError('Unsafe dependency auto policy')
        config=json.loads(path.read_text())
    else:config={}
    scope=config.setdefault(project,{}).setdefault(manager,[])
    if enabled and directory not in scope:scope.append(directory)
    if not enabled and directory in scope:scope.remove(directory)
    atomic_json(path,config)
    return {'project':project,'manager':manager,'directory':directory,'enabled':enabled}


def approve_dependency_request(request_id,automatic=False):
    """Local invocation explicitly approves one frozen request; no general network grant."""
    import fcntl
    import time
    import server
    server.recover_projects()
    folder=server.dependency_folder(request_id)
    with (folder/'operator.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        record=server.get_dependency_bundle_status(request_id)
        if record['status']!='awaiting_approval' and not (not automatic and record['status']=='failed'):raise ValueError('Request is not pending')
        if automatic and not server.dependency_auto_authorized(record):raise ValueError('No local automatic dependency approval')
        expected_names=('requirements.lock',) if record['manager']=='pip' else ('package.json','package-lock.json')
        expected_paths={(Path(record['directory'])/n).as_posix() for n in expected_names}
        if set(record['manifest_hashes'])!=expected_paths:raise ValueError('Invalid request manifests')
        with tempfile.TemporaryDirectory(prefix='harness-dependency-review-') as tmp:
            review=Path(tmp)
            for relative,expected in record['manifest_hashes'].items():
                info=server.read_file(record['project'],relative)
                if info['sha256']!=expected:raise ValueError('Manifest changed since request: '+relative)
                (review/Path(relative).name).write_bytes(info['text'].encode())
            print('APPROVED: exact manifest hashes:',json.dumps(record['manifest_hashes']),flush=True)
            record.update(status='preparing',started_at=time.time())
            server.write_build_record(folder,record)
            try:
                bundle=folder/'bundle.zip'
                # An explicit local retry can discard only the incomplete bundle for this request.
                if bundle.exists():
                    if bundle.is_symlink() or not bundle.is_file():raise ValueError('Unsafe incomplete bundle')
                    bundle.unlink()
                if record['manager']=='pip':
                    prepare_wheelhouse(str(review/'requirements.lock'),str(bundle))
                else:
                    expected=record['manifest_hashes'][(Path(record['directory'])/'package-lock.json').as_posix()]
                    prepare_npm_bundle(str(review/'package.json'),str(review/'package-lock.json'),str(bundle),expected)
                record.update(status='ready',bundle_sha256=sha(bundle),bundle_label='dependency-'+request_id+'.zip',finished_at=time.time())
                if record['manager']=='npm':record['bundle_revision']=server.NPM_BUNDLE_REVISION
                server.write_build_record(folder,record)
                print('READY: '+record['bundle_label']+'; no MCP restart required',flush=True)
                return record
            except BaseException as exc:
                record.update(status='failed',reason=type(exc).__name__,finished_at=time.time())
                server.write_build_record(folder,record)
                raise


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



def register_host_root(alias,absolute_path,projects):
    """Local-only consent: Desktop/Downloads roots, explicit project scope."""
    import server
    server.recover_projects()
    if not server.valid_label(alias) or alias.startswith('.'):raise ValueError('Invalid host root alias')
    path=Path(absolute_path)
    # No home root, drive root, or arbitrary system directory.
    if not path.is_absolute() or path.parts[:4]!=('/','mnt','c','Users') or len(path.parts) not in (6,7) or path.name not in ('Desktop','Downloads') or '..' in path.parts or (len(path.parts)==7 and path.parts[-2]!='OneDrive'):
        raise ValueError('Choose the actual Windows user Desktop or Downloads directory')
    names=projects.split(',')
    if not names or len(set(names))!=len(names):raise ValueError('Explicit distinct project list required')
    for name in names:server.project_root(name)
    with server.broker_dir(path) as fd:
        st=os.fstat(fd);identity=[st.st_dev,st.st_ino]
    policy=server.broker_policy()
    if alias in policy['roots']:raise ValueError('Alias already registered; revoke it before changing scope')
    if len(policy['roots'])>=8:raise ValueError('Host root limit')
    policy['roots'][alias]={'path':str(path),'identity':identity,'projects':names}
    atomic_json(server.STATE/'broker-policy.json',policy)
    return {'root':alias,'projects':names,'path':str(path),'restart_required':False}


def register_git_remote(project,repository,auth):
    """Local-only consent: bind an existing normal repository to its exact GitHub origin."""
    import server
    server.recover_projects()
    base=server.project_root(project)
    if not re.fullmatch(server.GIT_REPO_PATTERN,repository) or repository.endswith('.git') or auth not in ('public','gh','ssh'):
        raise ValueError('Expected owner/repository without .git and public, gh or ssh authentication')
    if (base/'.git').is_symlink() or not (base/'.git').is_dir():raise ValueError('Normal Git repository required')
    urls=subprocess.check_output(['/usr/bin/git','-C',str(base),'remote','get-url','--all','origin'],env=server.ENV,text=True,timeout=20).splitlines()
    expected={'https://github.com/'+repository,'https://github.com/'+repository+'.git','git@github.com:'+repository,'git@github.com:'+repository+'.git','ssh://git@github.com/'+repository,'ssh://git@github.com/'+repository+'.git'}
    if len(urls)!=1 or urls[0] not in expected:raise ValueError('Origin does not match the exact approved GitHub repository')
    push_urls=subprocess.check_output(['/usr/bin/git','-C',str(base),'remote','get-url','--push','--all','origin'],env=server.ENV,text=True,timeout=20).splitlines()
    if len(push_urls)!=1 or push_urls[0] not in expected:raise ValueError('Push origin does not match the approved GitHub repository')
    policy=server.broker_policy()
    if project in policy['git']:raise ValueError('Remote already registered; revoke before changing destination')
    if len(policy['git'])>=32:raise ValueError('Remote registration limit')
    st=base.stat();policy['git'][project]={'repository':repository,'auth':auth,'identity':[st.st_dev,st.st_ino]}
    atomic_json(server.STATE/'broker-policy.json',policy)
    return {'project':project,'repository':repository,'auth':auth,'restart_required':False}


def register_git_origin(project,auth):
    """Derive the exact GitHub repository from this project's existing origin."""
    import server
    server.recover_projects()
    base=server.project_root(project)
    url=subprocess.check_output(['/usr/bin/git','-C',str(base),'remote','get-url','origin'],env=server.ENV,text=True,stderr=subprocess.DEVNULL,timeout=20).strip()
    match=re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)('+server.GIT_REPO_PATTERN+r')',url)
    if not match:raise ValueError('Origin is not a plain GitHub URL; no registration')
    repository=match.group(1)
    if repository.endswith('.git'):repository=repository[:-4]
    return register_git_remote(project,repository,auth)


def revoke_broker_scope(kind,name):
    import server
    policy=server.broker_policy()
    if kind not in ('roots','git') or name not in policy[kind]:raise ValueError('Unknown broker scope')
    del policy[kind][name]
    atomic_json(server.STATE/'broker-policy.json',policy)
    return {'revoked':name,'kind':kind}


def _host_execute(server,record):
    project=record['project'];root=record['root'];parts=server.broker_path_parts(record['path'])
    server.broker_file_name(parts[-1]);expected=record['expected_sha256']
    with server.broker_host_dir(project,root,parts[:-1]) as fd,server.broker_open_read(fd,parts[-1]) as source:
        initial=os.fstat(source.fileno())
        def unchanged():
            current=os.stat(parts[-1],dir_fd=fd,follow_symlinks=False)
            if (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns)!=(initial.st_dev,initial.st_ino,initial.st_size,initial.st_mtime_ns,initial.st_ctime_ns):
                raise ValueError('Source changed during approval/execution')
        if hashlib.file_digest(source,'sha256').hexdigest()!=expected:raise ValueError('Source bytes changed since approval')
        unchanged()
        if record['operation']=='move':
            dest=server.broker_path_parts(record['destination']);server.broker_file_name(dest[-1])
            if Path(parts[-1]).suffix.lower()!=Path(dest[-1]).suffix.lower():raise ValueError('Destination extension mismatch')
            source.seek(0)
            with server.broker_host_dir(project,record['destination_root'],dest[:-1]) as dst:
                server.broker_copy(source,dst,dest[-1],expected)
            # If the source has changed, keep both copies; never remove new bytes.
            source.seek(0)
            if hashlib.file_digest(source,'sha256').hexdigest()!=expected:raise ValueError('Source changed after copy; both files preserved')
            unchanged()
        elif record['operation']=='replace_text':
            import io
            server.broker_file_name(parts[-1],True)
            data=record['text'].encode()
            if len(data)>16000 or b'\0' in data or server.digest(data)!=record['new_sha256']:raise ValueError('Replacement bytes changed')
            temp='.harness-replace-'+server.uuid.uuid4().hex
            server.broker_copy(io.BytesIO(data),fd,temp,record['new_sha256'])
            try:
                source.seek(0)
                if hashlib.file_digest(source,'sha256').hexdigest()!=expected:raise ValueError('Source bytes changed before replacement')
                unchanged()
                os.replace(temp,parts[-1],src_dir_fd=fd,dst_dir_fd=fd)
            finally:
                try:os.unlink(temp,dir_fd=fd)
                except FileNotFoundError:pass
            return {'operation':'replace_text','old_sha256':expected,'new_sha256':record['new_sha256']}
        elif record['operation']!='delete':raise ValueError('Invalid host operation')
        os.unlink(parts[-1],dir_fd=fd)
    return {'operation':record['operation'],'sha256':expected,'source_removed':True}


def _git_execute(server,record):
    project=record['project'];policy=server.git_broker_config(project)
    if policy['repository']!=record['repository']:raise ValueError('Remote approval changed')
    base=server.project_root(project);branch=server.git_broker_branch(record['branch'])
    oid=server.git_broker_oid(record['expected_commit'])
    cache=server.git_broker_cache(project)
    local=['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','protocol.allow=never','-c','protocol.file.allow=always','-c','protocol.ext.allow=never','-c','fetch.recurseSubmodules=false','-c','gc.auto=0']
    work=[*local,'-C',str(base)]
    run=server.git_broker_run
    if record['operation']=='pull':
        head=server.git_broker_oid(record['expected_head'])
        if run([*work,'rev-parse','--verify','HEAD'],server.ENV,20)!=head or run([*work,'branch','--show-current'],server.ENV,20)!=branch:
            raise ValueError('Local branch or HEAD changed')
        if run([*work,'status','--porcelain','--untracked-files=normal'],server.ENV,20):raise ValueError('Worktree/index not clean; resolve or commit changes first')
        if run([*local,'--git-dir='+str(cache),'rev-parse','--verify','refs/heads/'+branch],server.ENV,20)!=oid:
            raise ValueError('Fetched commit changed; review a new request')
        # Transfer only the exact cached ref. No remote network during merge.
        run([*work,'fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head','--no-auto-gc','--refmap=','--',str(cache),'refs/heads/'+branch],server.ENV)
        if run([*work,'rev-parse','--verify','HEAD'],server.ENV,20)!=head or run([*work,'status','--porcelain','--untracked-files=normal'],server.ENV,20):
            raise ValueError('Local state changed during fetch')
        run([*work,'merge','--ff-only','--no-edit',oid],server.ENV)
        actual=run([*work,'rev-parse','--verify','HEAD'],server.ENV,20)
        if actual!=oid:raise ValueError('Fast-forward result mismatch')
        return {'operation':'pull','head':actual}
    if record['operation']!='push':raise ValueError('Invalid Git operation')
    ref='refs/heads/'+branch
    if run([*work,'rev-parse','--verify',ref],server.ENV,20)!=oid:raise ValueError('Local branch changed')
    # Transfer the reviewed commit into the protected transport cache, not
    # an arbitrary repository configuration. The network push is non-force.
    transfer='refs/harness-push/'+record['id']
    run([*local,'--git-dir='+str(cache),'fetch','--no-tags','--no-recurse-submodules','--no-write-fetch-head','--no-auto-gc','--refmap=','--',str(base),ref+':'+transfer],server.ENV)
    if run([*local,'--git-dir='+str(cache),'rev-parse','--verify',transfer],server.ENV,20)!=oid:raise ValueError('Transferred commit differs from approval')
    args,env,url=server.git_broker_env(policy)
    run([*args,'--git-dir='+str(cache),'push','--porcelain','--',url,oid+':'+ref],env,180)
    verified=run([*args,'--git-dir='+str(cache),'ls-remote','--heads','--',url,ref],env,60)
    if verified!=oid+'\t'+ref:raise ValueError('Remote verification mismatch; inspect remote before retrying')
    return {'operation':'push','commit':oid,'remote_verified':True}


def _git_resolve_execute(server,record):
    project=record['project'];base=server.project_root(project)
    if server.git_inspect(project,'head')['output'].strip()!=record['expected_head']:raise ValueError('HEAD changed')
    unresolved=set(server.git_conflicts(project)['paths'])
    paths=[]
    for item in record['files']:
        path=item['path']
        if path not in unresolved or path in paths:raise ValueError('Index conflict state changed')
        info=server.read_file(project,path)
        if info['sha256']!=item['expected_sha256'] or re.search(r'^(<<<<<<< |=======\s*$|>>>>>>> )',info['text'],re.M):
            raise ValueError('Resolved file changed or still contains conflict markers')
        paths.append(path)
    # Only the selected conflict paths, literal pathspec, never stage all files.
    server.git_broker_run(['/usr/bin/git','--literal-pathspecs','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-C',str(base),'add','--',*paths],server.ENV,30)
    remaining=server.git_conflicts(project)['paths']
    if any(path in remaining for path in paths):raise ValueError('Selected conflicts still unresolved')
    return {'operation':'stage_resolved','paths':paths,'remaining_conflicts':remaining,'committed':False}


def approve_broker_request(request_id,confirm=None):
    """Only a local operator may execute a destructive file or Git write request."""
    import server,fcntl
    server.recover_projects()
    path=server.broker_request_path(request_id)
    lock=path.with_suffix('.lock')
    if lock.is_symlink():raise ValueError('Unsafe broker approval lock')
    with lock.open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        record=server.broker_status_request(request_id)
        if record.get('status')!='approval_required' or record.get('id')!=request_id:raise ValueError('Request already executed, interrupted, or invalid')
        if time.time()-record['created_at']>86400:raise ValueError('Approval expired; create a fresh request')
        print(json.dumps(record,ensure_ascii=False,indent=2),flush=True)
        if confirm is None:
            with open('/dev/tty','r+') as tty:
                tty.write('Approve exactly this operation? Type APPROVE: ');tty.flush()
                approved=tty.readline().strip()=='APPROVE'
        else:approved=confirm(record)
        if not approved:raise ValueError('Approval declined')
        # No automatic replay: an interruption after execution begins requires
        # inspecting the real source/ref state before issuing a new request.
        with server.deployment_admission():
            record.update(status='executing',started_at=time.time());server.broker_save(record)
            try:
                if record['kind']=='host':result=_host_execute(server,record)
                elif record['kind']=='git':result=_git_execute(server,record)
                elif record['kind']=='git_resolution':result=_git_resolve_execute(server,record)
                else:raise ValueError('Invalid request kind')
                record.update(status='succeeded',result=result)
            except Exception as exc:
                record.update(status='failed',error=type(exc).__name__,detail=str(exc)[:300])
                raise
            finally:
                record.pop('text',None)
                record['finished_at']=time.time();server.broker_save(record)
                server.audit('broker_approved_execution',id=request_id,kind=record['kind'],project=record['project'],status=record['status'])
        return record



def register_ios_device(project,udid,process):
    import server
    server.recover_projects()
    if not server.IOS_UDID.fullmatch(udid) or not server.IOS_PROCESS.fullmatch(process):raise ValueError('Invalid UDID or exact app process')
    path=server.ios_policy_path(project)
    atomic_json(path,{'project':project,'identity':server.dynamic_identity(server.project_root(project)),'udid':udid,'process':process})
    print('Registered exact USB device and process for '+project+'; identifiers are not returned by MCP.')

def register_fifa_diagnostics():
    import server
    server.recover_projects()
    policy=server.ios_policy('fifa16')
    if policy['process']!='fifa':raise ValueError('Expected locally registered FIFA process')
    policy['diagnostic_bundle']=server.FIFA_DIAGNOSTIC_BUNDLE
    atomic_json(server.ios_policy_path('fifa16'),policy)
    print('Approved read-only access to exactly two FIFA16 diagnostic files.')

def enable_fifa_install():
    import server
    server.recover_projects()
    p=server.ios_policy('fifa16')
    if p['process']!='fifa':raise ValueError('Expected FIFA device registration')
    tools=server.ios_install_tools()
    materials=server.ios_install_material()
    server.ios_install_profile(tools,materials,p['udid'])
    atomic_json(server.ios_install_policy_path(),{'identity':p['identity'],'device_hash':server.digest(p['udid'].encode()),'bundle':server.FIFA_DIAGNOSTIC_BUNDLE,'tool_hashes':server.ios_install_fingerprint([Path(x) for x in tools.values()]),'material_hashes':server.ios_install_fingerprint(materials)})
    print('Approved exact-device FIFA updates from HarnessOutputs; no uninstall or arbitrary app.')

def show_fifa_install_progress():
    import server
    server.recover_projects()
    records=[]
    for path in (server.STATE/'broker-requests').glob('*.json'):
        try:
            value=server.broker_status_request(path.stem)
            if value.get('kind')=='ios_install':records.append(value)
        except (OSError,ValueError):continue
    if not records:
        print('No FIFA installation requested.');return
    record=max(records,key=lambda v:v['created_at'])
    pct=record.get('percent')
    print('FIFA16 installation: '+record['status'])
    print('Stage: '+record.get('stage','unknown'))
    print('Progress: '+(str(pct)+'%' if type(pct) is int else 'not reported by tool'))
    print('Request: '+record['id'])
    if record.get('reason'):print(record['reason'])


def patch_fifa_cider_source(root):
    # Reviewed exact upstream source bytes. Reject drift, not best-effort patching.
    pins={
        'crates/plume_core/src/utils/certificate.rs':'b7e987935ca95347e3275ace2fc0fbda67a9b033',
        'apps/src/commands/sign/mod.rs':'b5794cc79cb2673fa33daf2dcc2742af148efa3b',
        'apps/src/commands/sign/signer.rs':'d59b716303e81eb9d8333b377c3d552159db5aeb',
    }
    def load(name):
        path=root/name;raw=path.read_bytes()
        if hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=pins[name]:raise ValueError('Unexpected upstream provider source: '+name)
        return path,raw.decode()
    path,src=load('crates/plume_core/src/utils/certificate.rs')
    start=src.index('        let cert_serial_numbers = certs')
    end=src.index('        // We need to save the machine_id',start)
    src=src[:start]+'''        // Harness: certificate quota is a hard error. Never revoke any certificate.
        let cert_id = session.qh_submit_cert_csr(&team_id, cert_csr.clone(), machine_name).await?.cert_request;

'''+src[end:]
    src=src.replace('        certs: Vec<Cert>,\n    ) -> Result<(Cert, RsaPrivateKey), Error>', '        _certs: Vec<Cert>,\n    ) -> Result<(Cert, RsaPrivateKey), Error>')
    if 'qh_revoke_cert' in src:raise ValueError('Certificate revocation not fully removed')
    path.write_text(src)
    path,src=load('apps/src/commands/sign/mod.rs')
    old='        PostSignAction::Install => Some(select_target(&args.device).await?),'
    if src.count(old)!=1:raise ValueError('Provider export device contract changed')
    src=src.replace(old,old+'\n        PostSignAction::Export(_) if sign_args_has_explicit_device_target(&args) => Some(select_target(&args.device).await?),')
    path.write_text(src)
    path,src=load('apps/src/commands/sign/signer.rs')
    old='let team_id = resolve_team_id(&session, &account, None, false)?;'
    if src.count(old)!=1:raise ValueError('Provider team selection changed')
    src=src.replace(old,'let team_id = resolve_team_id(&session, &account, Some("5Y369ZA474"), false)?;')
    path.write_text(src)


# Keep the upstream Cider revision and the three exact dependency commits.
# The old PlumeImpactor remotes return 404; the same Git objects exist in
# their upstream public repositories. Do not substitute newer versions.
FIFA_CIDER_DEPENDENCIES={
    'Cargo.toml':('79694f99aa2b05f72c3acfadc6a18c02cbbd20e2',(
        ('https://github.com/PlumeImpactor/plume-idevice','5e350a','https://github.com/jkcoxson/idevice','5e350ab4eaac8a18aa65bfd3893604575d4ce865'),
    )),
    'crates/plume_core/Cargo.toml':('8a2164be328f93a6d55f593edec1cbd28b7b6ffd',(
        ('https://github.com/PlumeImpactor/plume-apple-platform-rs','428b42f','https://github.com/indygreg/apple-platform-rs','428b42f059bbf0b17104f9ad448b5dab3ef79f53'),
        ('https://github.com/PlumeImpactor/omnisette','c5c4cf2','https://github.com/SideStore/apple-private-apis','c5c4cf29a4d0baea632bf50efbc161eb88df57b9'),
    )),
}

def repair_fifa_cider_dependencies(root):
    edits=[]
    for name,(pin,replacements) in FIFA_CIDER_DEPENDENCIES.items():
        path=root/name;raw=path.read_bytes()
        if hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=pin:raise ValueError('Unexpected upstream dependency manifest: '+name)
        src=raw.decode()
        for old,rev,new,full in replacements:
            before='git = "'+old+'", rev = "'+rev+'"'
            after='git = "'+new+'", rev = "'+full+'"'
            if src.count(before)!=1 or not full.startswith(rev):raise ValueError('Unexpected dependency pin: '+name)
            src=src.replace(before,after)
        edits.append((path,src))
    for path,src in edits:path.write_text(src)
    print('Repaired three unavailable dependency remotes; original commit identities preserved.')



def fifa_confirmation_matches(value,expected):
    value=value.strip()
    # Some terminals include bracketed-paste delimiters in raw input.
    if value.startswith('\x1b[200~') and value.endswith('\x1b[201~'):
        value=value[len('\x1b[200~'):-len('\x1b[201~')].strip()
    return value==expected

def confirm_fifa_local(expected,prompt):
    # Read the controlling terminal, not piped stdin or xargs input.
    with open('/dev/tty','r',encoding='utf-8') as reader,open('/dev/tty','w',encoding='utf-8') as writer:
        for _ in range(3):
            writer.write(prompt);writer.flush()
            value=reader.readline()
            if not value:break
            if fifa_confirmation_matches(value,expected):return True
            writer.write('Confirmation did not match. Type exactly '+expected+' (Ctrl-C to cancel).\n');writer.flush()
    return False

def fifa_provider_target_cache():
    path=STATE/'ios-provider-build-cache'
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    if any(p.is_symlink() for p in (path,*path.parents)):raise ValueError('Unsafe provider build cache path')
    st=path.stat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:raise ValueError('Provider build cache must be private')
    return path


def prepare_fifa_apple_provider():
    import server
    if not sys.stdin.isatty() or not sys.stdout.isatty():raise ValueError('Local interactive terminal required')
    cargo=shutil.which('cargo');git=shutil.which('git')
    if not cargo or not git or not shutil.which('cmake') or not shutil.which('g++'):raise ValueError('Install Rust (rustup), Git, CMake and g++ locally first')
    print('Build pinned Cider source plus exact no-revocation/team/USB-export patches.')
    print('This downloads and compiles third-party Rust dependencies before Apple login; review their trust locally.')
    if not confirm_fifa_local('BUILD','Type BUILD to authorize local network build: '):raise ValueError('Provider build not authorized')
    target=fifa_provider_target_cache()
    print('Cargo build cache retained across retries: '+str(target))
    with tempfile.TemporaryDirectory(prefix='cider-fifa-build-') as tmp:
        root=Path(tmp)/'source';root.mkdir()
        env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','CARGO_NET_GIT_FETCH_WITH_CLI':'true','CARGO_TARGET_DIR':str(target)}
        subprocess.run([git,'init','-q',str(root)],check=True,env=env)
        subprocess.run([git,'-C',str(root),'fetch','--depth','1','https://github.com/Battzz/cider-cli.git',server.FIFA_CIDER_REV],check=True,env=env)
        subprocess.run([git,'-C',str(root),'checkout','--detach','FETCH_HEAD'],check=True,env=env)
        if subprocess.check_output([git,'-C',str(root),'rev-parse','HEAD'],text=True,env=env).strip()!=server.FIFA_CIDER_REV:raise ValueError('Provider revision differs')
        patch_fifa_cider_source(root)
        repair_fifa_cider_dependencies(root)
        if not (root/'Cargo.lock').exists():
            subprocess.run([cargo,'generate-lockfile'],cwd=root,env=env,check=True)
        print('Resolved Cargo.lock SHA256: '+sha(root/'Cargo.lock'))
        subprocess.run([cargo,'build','--locked','--release','-p','cider'],cwd=root,env=env,check=True)
        binary=target/'release'/'cider'
        if not binary.is_file():raise ValueError('Provider build output unavailable')
        if binary.is_symlink() or not stat.S_ISREG(binary.stat().st_mode):raise ValueError('Unsafe provider executable')
        built_sha=sha(binary)
        print('Built provider SHA256: '+built_sha)
        if not confirm_fifa_local('INSTALL','Type INSTALL to approve the exact local provider executable: '):raise ValueError('Provider install not authorized; build cache preserved')
        if sha(binary)!=built_sha:raise ValueError('Provider executable changed after approval')
        subprocess.run(['sudo','install','-o','root','-g','root','-m','0755',str(binary),str(server.FIFA_APPLE_PROVIDER)],check=True)
    print('Provider installed; use --enable-fifa-apple-install for local Apple login.')

def enable_fifa_apple_install():
    import server
    server.recover_projects()
    if not sys.stdin.isatty() or not sys.stdout.isatty():raise ValueError('Local interactive terminal required')
    p=server.ios_policy('fifa16')
    if p['process']!='fifa' or server.ios_connection(p)['status']!='ready':raise ValueError('Registered FIFA USB device must be ready')
    tools=server.ios_install_tools('apple')
    installed=server.ios_install_installed(tools,p['udid'])
    if not installed:raise ValueError('Existing FIFA installation required')
    appid=installed.get('ApplicationIdentifier') or installed.get('Entitlements',{}).get('application-identifier')
    if appid and appid!=server.FIFA_APPLE_TEAM+'.'+server.FIFA_DIAGNOSTIC_BUNDLE:raise ValueError('Existing signing team differs')
    print('Use the SAME Apple account as Sideloadly. Cider uses Apple developer services and an Anisette provider.')
    print('The existing certificates will not be revoked by the patched provider. Login/2FA stay in this terminal.')
    if not confirm_fifa_local('ENABLE','Type ENABLE to authorize Apple session provisioning and FIFA updates: '):raise ValueError('Apple session not authorized')
    server.ios_apple_home(create=True)
    env=server.ios_apple_env()
    if 'TERM' in os.environ:env['TERM']=os.environ['TERM']
    subprocess.run([tools['cider'],'account','login'],env=env,umask=0o077,check=True)
    subprocess.run([tools['cider'],'account','team','-t',server.FIFA_APPLE_TEAM],env=env,umask=0o077,check=True)
    if not server.ios_apple_session_present():raise ValueError('Private Apple session unavailable')
    atomic_json(server.ios_install_policy_path(),{'identity':p['identity'],'device_hash':server.digest(p['udid'].encode()),'bundle':server.FIFA_DIAGNOSTIC_BUNDLE,'provider':'apple','team':server.FIFA_APPLE_TEAM,'tool_hashes':server.ios_install_fingerprint([Path(x) for x in tools.values()])})
    print('Apple session approved for the existing FIFA app and device. No password or 2FA is sent to MCP.')


def revoke_fifa_install():
    import server
    server.ios_install_policy_path().unlink(missing_ok=True)
    print('Future FIFA installation requests disabled.')

def revoke_ios_device(project):
    import server
    server.recover_projects()
    p=server.ios_policy_path(project)
    if p.is_symlink():raise ValueError('Unsafe iOS policy')
    p.unlink(missing_ok=True)
    print('iOS device registration revoked for '+project)

def copy_gradle_modules(source,destination):
    # Import only the operator-selected modules-2 tree. Never execute cache contents.
    source=Path(source).expanduser()
    if not source.is_absolute() or source.name!='modules-2' or '..' in source.parts or any(p.is_symlink() for p in (source,*source.parents)) or not source.is_dir():raise ValueError('Select a real absolute modules-2 directory')
    destination.mkdir(mode=0o700)
    count=total=0
    for parent,dirs,files in os.walk(source,followlinks=False):
        base=Path(parent);target=destination/base.relative_to(source)
        for name in dirs:
            p=base/name
            if p.is_symlink() or not p.is_dir():raise ValueError('Unsafe Gradle cache directory')
            (target/name).mkdir(mode=0o700)
        for name in files:
            if name.endswith('.lock') or name=='gc.properties':continue
            p=base/name
            fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
            with os.fdopen(fd,'rb') as f:
                before=os.fstat(f.fileno())
                if not stat.S_ISREG(before.st_mode):raise ValueError('Non-regular Gradle cache entry')
                count+=1;total+=before.st_size
                if count>100000 or total>8*1024**3:raise ValueError('Gradle cache import limit')
                with (target/name).open('xb') as out:
                    remaining=before.st_size
                    while remaining:
                        chunk=f.read(min(1024*1024,remaining))
                        if not chunk:raise ValueError('Gradle cache changed during import')
                        out.write(chunk);remaining-=len(chunk)
                    if f.read(1):raise ValueError('Gradle cache changed during import')
                after=os.fstat(f.fileno())
                if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):raise ValueError('Gradle cache changed during import')
    if count==0:raise ValueError('Empty Gradle cache')
    return {'files':count,'bytes':total}

def exchange_gradle_cache(stage,destination):
    # Linux renameat2 exchange is atomic: active bind mounts retain old inodes.
    # Preserve the old cache. Never recursively delete it while jobs may use it.
    import ctypes
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):raise ValueError('Unsafe existing Gradle cache')
    if not destination.exists():
        os.rename(stage,destination);return None
    libc=ctypes.CDLL(None,use_errno=True)
    exchange=getattr(libc,'renameat2',None)
    if exchange is None:raise ValueError('Atomic cache exchange unavailable; existing cache unchanged')
    exchange.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];exchange.restype=ctypes.c_int
    if exchange(-100,os.fsencode(stage),-100,os.fsencode(destination),2)!=0:
        raise OSError(ctypes.get_errno(),'Atomic cache exchange failed; existing cache unchanged')
    return stage

def approve_gradle_cache(request_id,source):
    """Explicit local invocation imports a prepared cache; normal jobs remain offline."""
    import server,fcntl
    server.recover_projects()
    path=server.broker_request_path(request_id)
    lock=path.with_suffix('.lock')
    if lock.is_symlink():raise ValueError('Unsafe request lock')
    with lock.open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        record=server.broker_status_request(request_id)
        if record.get('id')!=request_id or record.get('kind')!='gradle_cache' or record.get('operation')!='refresh_read_only_cache' or record.get('status')!='approval_required' or time.time()-record['created_at']>86400:raise ValueError('Invalid or expired Gradle cache request')
        project=record['project'];server.gradle_cache_status(project)
        root=server.runtime_root(project);st=root.stat()
        if record['project_identity']!=server.dynamic_identity(server.project_root(project)) or record['runtime_identity']!=[st.st_dev,st.st_ino]:raise ValueError('Project or runtime identity changed')
        runtime_lock=root/'.gradle-refresh.lock'
        if runtime_lock.is_symlink():raise ValueError('Unsafe runtime lock')
        with runtime_lock.open('a') as runtime_guard:
            fcntl.flock(runtime_guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            stage=Path(tempfile.mkdtemp(prefix='.gradle-refresh-',dir=root))
            swapped=False
            record.update(status='executing',started_at=time.time());server.broker_save(record)
            try:
                stats=copy_gradle_modules(source,stage/'modules-2')
                marker={**stats,'updated_at':time.time(),'request_id':request_id}
                atomic_json(stage/'harness-refresh.json',marker)
                old=exchange_gradle_cache(stage,root/'dependency-cache');swapped=True
                record.update(status='succeeded',result={**marker,'previous_cache_preserved':old is not None,'restart_required':False})
            except BaseException as exc:
                record.update(status='failed',error=type(exc).__name__)
                raise
            finally:
                if not swapped and stage.exists():shutil.rmtree(stage)
                record['finished_at']=time.time();server.broker_save(record)
                server.audit('gradle_cache_refresh',project=project,status=record['status'],id=request_id)
            return record


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check',action='store_true')
    g.add_argument('--install-system',action='store_true',help='Explicitly install fixed Ubuntu APT toolchain packages (sudo)')
    g.add_argument('--install-toolchain',choices=sorted(TOOLCHAINS),help='Explicit local APT install for a generic language profile')
    g.add_argument('--register-existing',metavar='PROJECT',help='Explicit local adoption of an existing direct workspace child')
    g.add_argument('--clone-github',nargs=2,metavar=('OWNER_REPO','NEW_PROJECT'))
    g.add_argument('--publish-new-github',nargs=4,metavar=('PROJECT','BRANCH','COMMIT_SHA','OWNER_REPO'),help='Explicit local publication of exact reviewed commit to new private repo')
    g.add_argument('--approve-dependency-request',metavar='REQUEST_ID',help='Explicit local consent to fetch one manifest-bound dependency bundle')
    g.add_argument('--auto-prepare-dependency-request',metavar='REQUEST_ID',help='Internal: enforce local auto policy or exact approved repair')
    g.add_argument('--enable-auto-dependencies',nargs=3,metavar=('PROJECT','MANAGER','DIRECTORY'))
    g.add_argument('--disable-auto-dependencies',nargs=3,metavar=('PROJECT','MANAGER','DIRECTORY'))
    g.add_argument('--dependency-request-status',metavar='REQUEST_ID',help='Review exact request metadata without network access')
    g.add_argument('--npm-bundle',nargs=4,metavar=('PACKAGE_JSON','LOCK','NEW_ZIP','LOCK_SHA256'))
    g.add_argument('--register-host-root',nargs=3,metavar=('ALIAS','WINDOWS_PATH','PROJECTS_CSV'),help='Locally authorize Desktop/Downloads access for named projects')
    g.add_argument('--register-git-origin',nargs=2,metavar=('PROJECT','AUTH'),help='Locally authorize the existing exact GitHub origin')
    g.add_argument('--register-git-remote',nargs=3,metavar=('PROJECT','OWNER_REPO','AUTH'),help='Locally authorize exact existing GitHub origin; public, gh or ssh')
    g.add_argument('--revoke-broker-scope',nargs=2,metavar=('KIND','NAME'),help='Revoke roots or git registration')
    g.add_argument('--approve-broker-request',metavar='REQUEST_ID',help='Review and execute one exact host move/delete or Git pull/push')
    g.add_argument('--register-input',nargs=4,metavar=('PROJECT','LABEL','FILE','SHA256'))
    g.add_argument('--register-runtime-profile',nargs=3,metavar=('PROJECT','PROFILE_NAME','PROFILE_JSON'),help='Register an already staged, locally reviewed toolchain declaration')
    g.add_argument('--approve-source',nargs=3,metavar=('PROJECT','REVIEWED_PATH','SHA256'),help='Explicit local approval of exact reviewed source code bytes')
    g.add_argument('--approve-java-source',nargs=3,metavar=('PROJECT','REVIEWED_PATH','SHA256'),help='Explicit local approval of exact reviewed Java source bytes for offline snapshots only')
    g.add_argument('--wheelhouse',nargs=2,metavar=('LOCK','NEW_ZIP'))
    g.add_argument('--boot-record',action='store_true')
    g.add_argument('--boot-verify',action='store_true')
    g.add_argument('--register-ios-device',nargs=3,metavar=('PROJECT','UDID','PROCESS'))
    g.add_argument('--register-fifa-diagnostics',action='store_true')
    g.add_argument('--prepare-fifa-apple-provider',action='store_true')
    g.add_argument('--enable-fifa-apple-install',action='store_true')
    g.add_argument('--enable-fifa-install',action='store_true')
    g.add_argument('--fifa-install-progress',action='store_true')
    g.add_argument('--revoke-fifa-install',action='store_true')
    g.add_argument('--revoke-ios-device',metavar='PROJECT')
    g.add_argument('--approve-gradle-cache',nargs=2,metavar=('REQUEST_ID','MODULES_2_PATH'))
    a=p.parse_args()
    try:
        if a.register_ios_device:register_ios_device(*a.register_ios_device);return 0
        if a.register_fifa_diagnostics:register_fifa_diagnostics();return 0
        if a.prepare_fifa_apple_provider:prepare_fifa_apple_provider();return 0
        if a.enable_fifa_apple_install:enable_fifa_apple_install();return 0
        if a.enable_fifa_install:enable_fifa_install();return 0
        if a.fifa_install_progress:show_fifa_install_progress();return 0
        if a.revoke_fifa_install:revoke_fifa_install();return 0
        if a.revoke_ios_device:revoke_ios_device(a.revoke_ios_device);return 0
        if a.approve_gradle_cache:
            print(json.dumps(approve_gradle_cache(*a.approve_gradle_cache),indent=2));return 0
        if a.check:return host_check()
        if a.install_system or a.install_toolchain:
            osinfo=Path('/etc/os-release').read_text()
            if not re.search(r'^ID="?ubuntu"?$',osinfo,re.M):raise ValueError('Ubuntu only')
            subprocess.run(['sudo','apt-get','update'],check=True)
            subprocess.run(['sudo','apt-get','install','-y',*(TOOLCHAINS[a.install_toolchain] if a.install_toolchain else SYSTEM_PACKAGES)],check=True)
            print('System toolchain packages installed; existing user runtimes untouched.')
            return 0
        if a.register_existing:
            print('Registered existing project:',register_existing(CONF,a.register_existing));return 0
        if a.publish_new_github:
            publish_new_github(CONF,*a.publish_new_github);return 0
        if a.clone_github:
            print('Cloned and registered:',clone_github(CONF,*a.clone_github));return 0
        if a.dependency_request_status:
            import server
            server.recover_projects()
            print(json.dumps(server.get_dependency_bundle_status(a.dependency_request_status),indent=2));return 0
        if a.approve_dependency_request:approve_dependency_request(a.approve_dependency_request);return 0
        if a.auto_prepare_dependency_request:approve_dependency_request(a.auto_prepare_dependency_request,automatic=True);return 0
        if a.enable_auto_dependencies:print(json.dumps(set_dependency_auto_scope(*a.enable_auto_dependencies)));return 0
        if a.disable_auto_dependencies:print(json.dumps(set_dependency_auto_scope(*a.disable_auto_dependencies,enabled=False)));return 0
        if a.npm_bundle:prepare_npm_bundle(*a.npm_bundle);return 0
        if a.register_host_root:
            print(json.dumps(register_host_root(*a.register_host_root),ensure_ascii=False,indent=2));return 0
        if a.register_git_origin:
            print(json.dumps(register_git_origin(*a.register_git_origin),indent=2));return 0
        if a.register_git_remote:
            print(json.dumps(register_git_remote(*a.register_git_remote),indent=2));return 0
        if a.revoke_broker_scope:
            print(json.dumps(revoke_broker_scope(*a.revoke_broker_scope),indent=2));return 0
        if a.approve_broker_request:
            print(json.dumps(approve_broker_request(a.approve_broker_request),ensure_ascii=False,indent=2));return 0
        if a.register_input:
            path=register_input(CONF,*a.register_input)
            print('Registered read-only input:',path)
            print('Deploy/restart after active jobs finish to load updated configuration.')
            return 0
        if a.register_runtime_profile:
            print(json.dumps(register_runtime_profile(*a.register_runtime_profile),indent=2));return 0
        if a.approve_source:
            print('Approved exact reviewed source:',approve_source(CONF,*a.approve_source))
            print('Reload configuration after active jobs finish.');return 0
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
