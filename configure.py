"""Local-only configuration; no tunnel credentials."""
import argparse, json, os
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--workspace', default='~/workspace')
p.add_argument('--project', action='append', required=True, help='project name, repeatable')
p.add_argument('--exclude', action='append', default=[], help='project:top-level-name, repeatable')
p.add_argument('--worker-limit', type=int, default=12)
p.add_argument('--export-directory', help='dedicated preexisting local output directory')
p.add_argument('--input', action='append', default=[], help='project:label:absolute-file, repeatable')
p.add_argument('--replace', action='store_true')
a = p.parse_args()
root = Path(a.workspace).expanduser().resolve()
projects = {}
for name in a.project:
    if Path(name).name != name or name in ('', '.', '..') or not (root/name).is_dir() or (root/name).is_symlink(): p.error(f'Invalid project: {name}')
    projects[name] = {'snapshot_exclude': []}
for entry in a.exclude:
    name, sep, value = entry.partition(':')
    if not sep or name not in projects or Path(value).name != value or value in ('', '.', '..'): p.error(f'Invalid exclusion: {entry}')
    projects[name]['snapshot_exclude'].append(value)
for entry in a.input:
    name, sep, rest = entry.partition(':'); label, sep2, filename = rest.partition(':')
    src = Path(filename).expanduser()
    if not sep or not sep2 or name not in projects or not label or label in ('.','..') or not all(c.isascii() and (c.isalnum() or c in '._-') for c in label) or not src.is_absolute() or not src.is_file() or src.is_symlink(): p.error(f'Invalid input: {entry}')
    projects[name].setdefault('inputs', {})[label] = str(src)
extra = {}
if a.export_directory:
    dest = Path(a.export_directory).expanduser()
    if not dest.is_absolute() or not dest.is_dir() or dest.is_symlink(): p.error('Export directory must be a dedicated existing absolute directory')
    extra['export_directory'] = str(dest)
if not 1 <= a.worker_limit <= 32: p.error('worker limit 1..32')
config = Path.home()/'.config/wsl-dev-harness/config.json'
config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
if config.exists() and not a.replace: p.error('Existing config: use --replace explicitly')
os.umask(0o077)
tmp = config.with_suffix('.tmp')
with tmp.open('x') as f:
    json.dump({'workspace':str(root),'projects':projects,'worker_limit':a.worker_limit,'memory_per_worker_mib':1536,'reserve_memory_mib':2048,'reserve_cpu':2,**extra},f,indent=2)
    f.write('\n')
os.replace(tmp,config)
print(config)
