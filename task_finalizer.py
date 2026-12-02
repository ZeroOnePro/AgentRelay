"""Task-owned workspace finalization; never accepts arbitrary deletion paths.

The controller owns root (private directory) and records inode identity at
creation. Only the exact disposable work directory is eligible. Session,
logs, manifests, source checkout, shared caches and exported results remain.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

def _id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{32}",value):
        raise ValueError("Invalid task ID")
    return value

def _identity(p):
    s=p.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode&0o077:
        raise ValueError("Unsafe task-owned directory")
    return [s.st_dev,s.st_ino]

def _root(root):
    root=Path(root)
    if not root.is_absolute() or root.resolve()!=root:
        raise ValueError("Canonical private root required")
    _identity(root)
    return root

@contextlib.contextmanager
def _guard(folder):
    flags=os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW
    fd=os.open(folder/"finalize.lock",flags,0o600)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.getuid():
            raise ValueError("Unsafe lock")
        fcntl.flock(fd,fcntl.LOCK_EX)
        yield
    finally:os.close(fd)

def _save(folder,value):
    fd,tmp=tempfile.mkstemp(dir=folder,prefix=".finalize-")
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(value,f,sort_keys=True)
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,folder/"finalize.json")
        fd=os.open(folder,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def create(root,task_id,populate=None):
    root=_root(root);folder=root/_id(task_id)
    folder.mkdir(mode=0o700)
    work=folder/"work"
    try:
        if populate is None:work.mkdir(mode=0o700)
        else:populate(work)
        session=folder/"session";session.mkdir(mode=0o700)
        _save(folder,{"task_id":task_id,"folder_identity":_identity(folder),
                      "work_identity":_identity(work),"state":"retained"})
    except Exception:
        # Folder is freshly allocated, never exposed to a worker.
        if shutil.rmtree.avoids_symlink_attacks:shutil.rmtree(folder)
        raise
    return work,session

def finalize(root,task_id,*,terminal,export_verified,active_references,
             recovery_required,dry_run=True):
    """Called by controller with independently established state/ownership.
    Failed or cancelled tasks retain work when required for recovery.
    A durable deleting marker permits safe reconciliation after interruption.
    """
    folder=_root(root)/_id(task_id)
    folder_id=_identity(folder)
    with _guard(folder):
        if _identity(folder)!=folder_id:raise ValueError("Task directory replaced")
        p=folder/"finalize.json"
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"r") as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.getuid() or s.st_size>65536:
                raise ValueError("Unsafe ownership manifest")
            r=json.load(f)
        if r.get("task_id")!=task_id or r.get("folder_identity")!=folder_id:
            raise ValueError("Ownership mismatch")
        work=folder/"work"
        if not os.path.lexists(work):
            if r.get("state") not in ("deleting","cleaned"):
                raise ValueError("Workspace disappeared outside finalizer")
            if not dry_run:
                r["state"]="cleaned";_save(folder,r)
            return {"state":"cleaned","removed":[]}
        if _identity(work)!=r.get("work_identity"):
            raise ValueError("Workspace identity changed")
        reasons=[]
        if terminal not in ("succeeded","failed","cancelled"):reasons.append("not_terminal")
        if active_references:reasons.append("active_reference")
        if recovery_required:reasons.append("recovery_required")
        if terminal=="succeeded" and export_verified is not True:reasons.append("export_unverified")
        if reasons:return {"state":"retained","reasons":reasons,"removed":[]}
        if dry_run:return {"state":"ready","remove":["work"],"preserve":["session","finalize.json","finalize.lock"]}
        if not shutil.rmtree.avoids_symlink_attacks:raise RuntimeError("Safe fd-based deletion unavailable")
        r["state"]="deleting";_save(folder,r)
        shutil.rmtree(work)
        r["state"]="cleaned";_save(folder,r)
        return {"state":"cleaned","removed":["work"]}
