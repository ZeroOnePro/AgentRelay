"""Local-only configuration; no tunnel credentials."""
import argparse, json, os
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--workspace', default='~/workspace')
p.add_argument('--project', action='append', required=True, help='project name, repeatable')
p.add_argument('--exclude', action='append', default=[], help='project:top-level-name, repeatable')
p.add_argument('--worker-limit', type=int, default=12)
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
if not 1 <= a.worker_limit <= 32: p.error('worker limit 1..32')
config = Path.home()/'.config/wsl-dev-harness/config.json'
config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
if config.exists() and not a.replace: p.error('Existing config: use --replace explicitly')
os.umask(0o077)
tmp = config.with_suffix('.tmp')
with tmp.open('x') as f:
    json.dump({'workspace':str(root),'projects':projects,'worker_limit':a.worker_limit,'memory_per_worker_mib':1536,'reserve_memory_mib':2048,'reserve_cpu':2},f,indent=2)
    f.write('\n')
os.replace(tmp,config)
print(config)
