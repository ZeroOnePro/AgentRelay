"""Project-scoped execution for Chat clients. The runner has no model backend."""

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from contextvars import ContextVar
import fcntl
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

MAX_LOG = 512 * 1024
MAX_TEXT = 256 * 1024
MAX_WORKSPACES = 16
MAX_JOBS = 64
MAX_FILES = 120_000
MAX_BYTES = 2 * 1024**3
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
HEX = re.compile(r"[0-9a-f]{32}")
CLIENT = ContextVar("agentrelay_client", default="local")
DIR_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
HOST_ENV = {
    "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
    "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
    "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus",
}
BLOCKED_NAMES = {
    ".git", ".ssh", ".aws", ".gnupg", ".config", ".docker", ".kube", ".npmrc",
    ".netrc", ".pypirc", ".git-credentials", ".gitconfig", ".venv", "node_modules",
}
KEY_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("AgentRelay requires an owner-only directory")
    return path


def forbidden(name):
    name = name.lower()
    return (name in BLOCKED_NAMES or name.startswith((".env", "id_rsa", "id_ed25519"))
            or Path(name).suffix in KEY_SUFFIXES
            or any(x in name for x in ("credential", "secret", "service-account")))


def components(relative, *, allow_root=False):
    if not relative or len(relative) > 1024 or "\\" in relative or "\0" in relative:
        raise ValueError("Use a relative project path")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or (not path.parts and not allow_root):
        raise ValueError("Use a relative project path")
    return path.parts


@contextmanager
def directory_at(root, parts=()):
    fd = os.open(root, DIR_FLAGS)
    try:
        for part in parts:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_at(parent, name, limit=MAX_TEXT):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("Expected a bounded regular file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("File exceeds the read limit")
        return data, info


def save_json(path, value):
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def copy_reviewed_source(source, destination):
    """Copy eligible working files by descriptor, without credentials or Git history."""
    entries = size = 0

    def copy_tree(fd, target, depth):
        nonlocal entries, size
        if depth > 32:
            raise ValueError("Source nesting limit exceeded")
        with os.scandir(fd) as children:
            for item in children:
                entries += 1
                if entries > MAX_FILES:
                    raise ValueError("Source entry limit exceeded")
                if forbidden(item.name):
                    continue
                path = target / item.name
                if item.is_dir(follow_symlinks=False):
                    child = os.open(item.name, DIR_FLAGS, dir_fd=fd)
                    try:
                        path.mkdir()
                        copy_tree(child, path, depth + 1)
                    finally:
                        os.close(child)
                elif item.is_file(follow_symlinks=False) and item.stat(follow_symlinks=False).st_nlink == 1:
                    data, info = read_at(fd, item.name, min(MAX_BYTES - size, 32 * 1024**2))
                    size += len(data)
                    path.write_bytes(data)
                    path.chmod(0o700 if info.st_mode & stat.S_IXUSR else 0o600)

    with directory_at(source) as fd:
        copy_tree(fd, destination, 0)


def check_workspace_size(root):
    entries = size = 0
    for _, dirs, files, fd in os.fwalk(root, follow_symlinks=False):
        for name in dirs + files:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            entries += 1
            size += max(info.st_size, info.st_blocks * 512)
            if entries > MAX_FILES or size > MAX_BYTES:
                raise ValueError("Workspace storage limit exceeded")


def scope_name(job):
    if not HEX.fullmatch(job):
        raise ValueError("Invalid operation ID")
    return f"agentrelay-{job}.scope"


def stop_scope(job):
    return subprocess.run(
        ["/usr/bin/systemctl", "--user", "stop", scope_name(job)],
        env=HOST_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=8,
    ).returncode


def scope_is_gone(job):
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState", "--value", scope_name(job)],
        env=HOST_ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
    )
    return result.stdout.strip() in (b"inactive", b"failed")


def sandbox_filter():
    """Allow local sockets. Block host transports such as WSL's AF_VSOCK."""
    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]

    class Comparison(ctypes.Structure):
        _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int),
                    ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]

    library.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(Comparison),
    ]
    context = library.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError("Cannot initialize seccomp")
    deny = 0x00050001  # SCMP_ACT_ERRNO(EPERM)
    try:
        # Three comparisons on argument 0 cannot form one libseccomp rule.
        # AF_UNIX, AF_INET and AF_INET6 are 1, 2 and 10 on Linux.
        for domain in (0, *range(3, 10)):
            comparison = Comparison(0, 4, domain, 0)  # SCMP_CMP_EQ
            if library.seccomp_rule_add_array(context, deny, library.seccomp_syscall_resolve_name(b"socket"),
                                              1, ctypes.byref(comparison)) != 0:
                raise RuntimeError("Cannot constrain socket domain")
        comparison = Comparison(0, 6, socket.AF_INET6, 0)  # SCMP_CMP_GT
        if library.seccomp_rule_add_array(context, deny, library.seccomp_syscall_resolve_name(b"socket"),
                                          1, ctypes.byref(comparison)) != 0:
            raise RuntimeError("Cannot constrain host socket domains")
        for syscall in (b"io_uring_setup", b"io_uring_register", b"io_uring_enter"):
            if library.seccomp_rule_add_array(context, deny, library.seccomp_syscall_resolve_name(syscall),
                                              0, None) != 0:
                raise RuntimeError("Cannot constrain asynchronous sockets")
        fd = os.memfd_create("agentrelay-seccomp")
        if library.seccomp_export_bpf(context, fd) != 0:
            os.close(fd)
            raise RuntimeError("Cannot export seccomp")
        os.lseek(fd, 0, os.SEEK_SET)
        return fd
    finally:
        library.seccomp_release(context)


def launch_sandbox(encoded):
    """Fixed local launcher. Verify the cgroup and then exec bubblewrap."""
    config = json.loads(base64.b64decode(encoded, validate=True))
    row, = [line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")]
    group = (Path("/sys/fs/cgroup") / row.lstrip("/")).resolve()
    if group.name != scope_name(config["job"]) or not group.is_relative_to("/sys/fs/cgroup"):
        raise RuntimeError("AgentRelay cgroup membership is missing")
    quota, period = (group / "cpu.max").read_text().split()
    if (int(quota) > int(period) or int((group / "memory.max").read_text()) > 1024**3
            or int((group / "pids.max").read_text()) > 128):
        raise RuntimeError("AgentRelay cgroup limits are missing")
    fd = sandbox_filter()
    os.set_inheritable(fd, True)
    with directory_at(config["workspace"]) as work:
        os.set_inheritable(work, True)
        command = [
            "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
            "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--seccomp", str(fd), "--hostname", "agentrelay",
            "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local",
        ]
        for path in ("/bin", "/sbin", "/lib", "/lib64"):
            if Path(path).exists():
                command.extend(("--ro-bind", path, path))
        command += [
            "--proc", "/proc", "--dev", "/dev", "--size", "268435456", "--tmpfs", "/tmp",
            "--ro-bind-fd" if config["read_only"] else "--bind-fd", str(work), "/work",
            "--chdir", "/work/" + config["cwd"], "--clearenv",
        ]
        environment = {
            "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/tmp",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "AgentRelay", "GIT_AUTHOR_EMAIL": "agentrelay@localhost",
            "GIT_COMMITTER_NAME": "AgentRelay", "GIT_COMMITTER_EMAIL": "agentrelay@localhost",
            "NPM_CONFIG_USERCONFIG": "/tmp/.npm-user", "NPM_CONFIG_GLOBALCONFIG": "/tmp/.npm-global",
            "NPM_CONFIG_OFFLINE": "true", "PYTHONPATH": "/work/.agentrelay-python",
        }
        if config.get("cache"):
            command += ["--ro-bind", config["cache"], "/deps"]
        if config.get("browser"):
            command += ["--ro-bind", config["browser"], "/browser"]
        for name, value in environment.items():
            command += ["--setenv", name, value]
        command += ["--", "/usr/bin/prlimit", "--fsize=268435456:268435456", "--nofile=512:512",
                    "--core=0:0", "--", *config["argv"]]
        os.execve(command[0], command, HOST_ENV)


class Workspaces:
    def __init__(self, root, state, *, imports=None, registry=False, read_only=(), browser=None):
        self.root = private_directory(root)
        self.state = private_directory(state)
        if (self.root.resolve().is_relative_to(self.state.resolve())
                or self.state.resolve().is_relative_to(self.root.resolve())):
            raise ValueError("Separate workspace files from AgentRelay state")
        self.imports = imports or {}
        self.registry = registry
        self.read_only = frozenset(read_only)
        self.browser = browser
        self.lock = threading.RLock()
        self.instance = (self.state / "service.lock").open("a")
        try:
            fcntl.flock(self.instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.instance.close()
            raise
        self.logger = logging.Logger("agentrelay.audit", logging.INFO)
        self.handler = RotatingFileHandler(self.state / "audit.jsonl", maxBytes=2**20, backupCount=4)
        self.logger.addHandler(self.handler)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agentrelay")
        self.active = {}
        self.quarantined = set()
        self.closing = False
        try:
            self.recover()
        except Exception:
            self.close()
            raise

    def audit(self, action, project, **fields):
        self.logger.info(json.dumps({"at": time.time(), "action": action, "project": project,
                                     "client": CLIENT.get(), **fields}))

    def paths(self, project):
        if not NAME.fullmatch(project):
            raise ValueError("Invalid project name")
        work, record = self.root / project, self.state / project
        if any(not stat.S_ISDIR(path.lstat().st_mode) for path in (work, record)):
            raise ValueError("Invalid workspace")
        identity = json.loads((record / "project.json").read_text())
        info = work.lstat()
        if identity["device"] != info.st_dev or identity["inode"] != info.st_ino:
            raise ValueError("Workspace was replaced. Local review required.")
        return work, record

    def projects(self):
        with self.lock:
            return sorted(path.name for path in self.state.iterdir()
                          if NAME.fullmatch(path.name) and (path / "project.json").is_file())

    def create(self, project, source=""):
        if not NAME.fullmatch(project) or (source and source not in self.imports):
            raise ValueError("Invalid name or source not locally approved")
        with self.lock:
            if len(self.projects()) >= MAX_WORKSPACES:
                raise ValueError("Workspace count limit reached")
            work, record = self.root / project, self.state / project
            if work.exists() or record.exists():
                raise ValueError("Workspace name already exists")
            work.mkdir(mode=0o700)
            try:
                record.mkdir(mode=0o700)
                if source:
                    copy_reviewed_source(self.imports[source], work)
                info = work.lstat()
                save_json(record / "project.json", {"device": info.st_dev, "inode": info.st_ino})
            except Exception:
                shutil.rmtree(work)
                if record.is_dir():
                    shutil.rmtree(record)
                raise
            self.audit("workspace_created", project, source=source)
            return self.status(project)

    def records(self, record):
        return sorted((json.loads(path.read_text()) for path in record.glob("*.job")
                       if HEX.fullmatch(path.stem)), key=lambda job: job["created_at"], reverse=True)

    def recover(self):
        for project in self.projects():
            _, folder = self.paths(project)
            for job in self.records(folder):
                if job["status"] == "storage_limit":
                    try:
                        check_workspace_size(self.paths(project)[0])
                    except (OSError, ValueError):
                        self.quarantined.add(project)
                if job["status"] in ("queued", "running", "cleanup_pending"):
                    if job["status"] != "queued" and not scope_is_gone(job["id"]):
                        stop_scope(job["id"])
                        if not scope_is_gone(job["id"]):
                            raise RuntimeError("Previous AgentRelay process scope is still active")
                    job.update(status="interrupted", exit_code=None, finished_at=time.time())
                    save_json(folder / (job["id"] + ".job"), job)
                    self.audit("interrupted", project, job=job["id"])

    def status(self, project):
        with self.lock:
            _, folder = self.paths(project)
            note = folder / "note.json"
            return {"project": project, "execution": "isolated, offline, Chat-controlled",
                    "profile": "read_only" if project in self.read_only else "development",
                    "npm_registry_enabled": self.registry and project not in self.read_only,
                    "browser_executable": ("/browser/" + self.browser.name) if self.browser else None,
                    "recent_jobs": [{k: v for k, v in job.items() if k != "diagnostics"}
                                    for job in self.records(folder)[:10]],
                    "context": json.loads(note.read_text()) if note.exists() else {"text": "", "revision": 0},
                    "requires_local_review": project in self.quarantined}

    def note(self, project, text, expected_revision):
        if len(text.encode()) > 4096:
            raise ValueError("Context exceeds 4096 bytes")
        with self.lock:
            current = self.status(project)["context"]
            if current["revision"] != expected_revision:
                raise ValueError("Context changed. Refresh workspace status.")
            _, folder = self.paths(project)
            updated = {"text": text, "revision": expected_revision + 1}
            save_json(folder / "note.json", updated)
            self.audit("context_updated", project, revision=updated["revision"])
            return updated

    def check_idle(self, project):
        if project in self.quarantined or project in self.active or self.closing:
            raise ValueError("Workspace is busy or requires local review")

    def file(self, project, path, text=None, expected=None):
        parts = components(path)
        if any(forbidden(part) for part in parts):
            raise ValueError("Restricted path")
        with self.lock:
            self.check_idle(project)
            if text is not None and project in self.read_only:
                raise ValueError("Project policy restricts writes")
            work, _ = self.paths(project)
            with directory_at(work, parts[:-1]) as parent:
                name = parts[-1]
                try:
                    data, info = read_at(parent, name)
                    current = hashlib.sha256(data).hexdigest()
                except FileNotFoundError:
                    if text is None:
                        raise
                    current = "NEW"
                    info = None
                if text is None:
                    if b"\0" in data:
                        raise ValueError("Expected UTF-8 text")
                    return {"text": data.decode(), "sha256": current}
                data = text.encode()
                if len(data) > MAX_TEXT or b"\0" in data or current != expected:
                    raise ValueError("Invalid text or stale file digest")
                temporary = ".agentrelay-write-" + uuid.uuid4().hex
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(data)
                        if info and info.st_mode & stat.S_IXUSR:
                            os.fchmod(stream.fileno(), 0o700)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
                finally:
                    try:
                        os.unlink(temporary, dir_fd=parent)
                    except FileNotFoundError:
                        pass
                digest = hashlib.sha256(data).hexdigest()
                self.audit("file_written", project, path=path, sha256=digest)
                return {"path": path, "sha256": digest}

    def start(self, project, request_id, cwd, argv, timeout, *, install=False, inspection=False):
        if not REQUEST_ID.fullmatch(request_id) or not 1 <= timeout <= 900:
            raise ValueError("Invalid request ID or timeout")
        if (not argv or len(argv) > 100 or any("\0" in arg or len(arg.encode()) > 24_000 for arg in argv)
                or sum(len(arg.encode()) for arg in argv) > 48_000):
            raise ValueError("Invalid argument list")
        parts = components(cwd, allow_root=True)
        cwd = "/".join(parts) or "."
        fingerprint = hashlib.sha256(json.dumps([cwd, argv, timeout, install, inspection]).encode()).hexdigest()
        with self.lock:
            work, folder = self.paths(project)
            if project in self.read_only and not inspection:
                raise ValueError("Project policy restricts command execution")
            previous = self.records(folder)
            for job in previous:
                if job["request_id"] == request_id:
                    if job["sha256"] != fingerprint:
                        raise ValueError("Request ID already used for different inputs")
                    return job
            self.check_idle(project)
            if len(self.active) >= 4:
                raise ValueError("AgentRelay queue is full")
            with directory_at(work, parts):
                pass
            if install and not self.registry:
                raise ValueError("npm registry access is disabled by local policy")
            job = {"id": uuid.uuid4().hex, "request_id": request_id, "sha256": fingerprint,
                   "created_at": time.time(), "status": "queued", "exit_code": None, "client": CLIENT.get(),
                   "kind": "npm_install" if install else ("inspection" if inspection else "command")}
            cancelled = threading.Event()
            guard = (self.state / "upgrade.lock").open("a")
            try:
                fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
                for old in previous[MAX_JOBS - 1:]:
                    (folder / (old["id"] + ".log")).unlink(missing_ok=True)
                    (folder / (old["id"] + ".job")).unlink()
                save_json(folder / (job["id"] + ".job"), job)
                self.audit("queued", project, job=job["id"], sha256=fingerprint, kind=job["kind"])
                self.active[project] = (job["id"], cancelled, guard)
                self.pool.submit(self.run, project, job, work, folder, cwd, argv, timeout, install,
                                 inspection, cancelled)
            except BlockingIOError as exc:
                guard.close()
                raise ValueError("AgentRelay is draining for an upgrade") from exc
            except Exception:
                self.active.pop(project, None)
                guard.close()
                raise
            return dict(job)

    def get_job(self, project, job_id, offset=0, limit=8192):
        if not HEX.fullmatch(job_id) or not 0 <= offset <= MAX_LOG or not 0 <= limit <= 32_768:
            raise ValueError("Invalid operation ID or log window")
        with self.lock:
            _, folder = self.paths(project)
            job = json.loads((folder / (job_id + ".job")).read_text())
            try:
                with (folder / (job_id + ".log")).open("rb") as stream:
                    stream.seek(offset)
                    data = stream.read(limit)
            except FileNotFoundError:
                data = b""
            duration = None
            if "finished_at" in job and "started_at" in job:
                duration = max(0, round((job["finished_at"] - job["started_at"]) * 1000))
            return {**job, "duration_ms": duration, "log": data.decode(errors="replace"),
                    "next_offset": offset + len(data)}

    def cancel(self, project, job_id):
        with self.lock:
            job = self.get_job(project, job_id, limit=1)
            active = self.active.get(project)
            if active and active[0] == job_id:
                active[1].set()
                self.audit("cancel_requested", project, job=job_id)
                return {"id": job_id, "cancel_requested": True}
            return {"id": job_id, "status": job["status"], "cancel_requested": False}

    def run(self, project, job, work, folder, cwd, argv, timeout, install, inspection, cancelled):
        job = dict(job)
        client_context = CLIENT.set(job["client"])
        jid = job["id"]
        path = folder / (jid + ".job")
        result, exit_code = "failed", None
        proc = None
        launched = False
        try:
            if cancelled.is_set():
                result = "cancelled"
                return
            job.update(status="running", started_at=time.time())
            save_json(path, job)
            deadline = time.monotonic() + timeout
            with (folder / (jid + ".log")).open("xb") as log, tempfile.TemporaryDirectory(dir=self.state) as temp:
                try:
                    cache = None
                    if install:
                        from agentrelay_packages import npm_cache

                        with directory_at(work, components(cwd, allow_root=True)) as descriptor:
                            package, _ = read_at(descriptor, "package.json")
                            lock, _ = read_at(descriptor, "package-lock.json", 2 * 1024**2)
                        cache = npm_cache(Path(temp), package, lock, cancelled, deadline)
                        log.write(b"Verified registry tarballs against package-lock.json\n")
                        log.flush()
                    if cancelled.is_set():
                        result = "cancelled"
                        return
                    settings = {"job": jid, "workspace": str(work), "argv": argv, "cwd": cwd,
                                "read_only": inspection,
                                "browser": str(self.browser.parent) if self.browser else None,
                                "cache": str(cache) if cache else None}
                    payload = base64.b64encode(json.dumps(settings).encode()).decode()
                    command = [
                        "/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--unit=" + scope_name(jid),
                        "--property=CPUQuota=100%", "--property=MemoryMax=1G", "--property=TasksMax=128",
                        "--property=RuntimeMaxSec=" + str(timeout + 10),
                        "--", "/usr/bin/python3", "-I", str(Path(__file__).resolve()), "--sandbox", payload,
                    ]
                    proc = subprocess.Popen(command, env=HOST_ENV, start_new_session=True,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    launched = True
                    result, exit_code = self.capture(proc, log, deadline, cancelled, work)
                except (OSError, ValueError, TimeoutError) as exc:
                    result = ("cancelled" if cancelled.is_set() else
                              "timeout" if time.monotonic() >= deadline else "failed")
                    message = (str(exc) if isinstance(exc, ValueError) else type(exc).__name__).encode()
                    log.write(message[:min(1024, MAX_LOG - log.tell())])
        finally:
            try:
                if launched and (proc.poll() is None or not scope_is_gone(jid)):
                    # Stop the launcher first so it cannot create the scope after cancellation.
                    if proc.poll() is None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait(timeout=5)
                    stop_scope(jid)
                    if not scope_is_gone(jid):
                        raise RuntimeError("Operation scope remains active")
                check_workspace_size(work)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                result = "cleanup_pending"
            except ValueError:
                result = "storage_limit"
            finally:
                if proc is not None and proc.stdout is not None:
                    proc.stdout.close()
            with self.lock:
                if result in ("cleanup_pending", "storage_limit"):
                    self.quarantined.add(project)
                job.update(status=result, exit_code=exit_code, finished_at=time.time())
                if not inspection:
                    from agentrelay_inspect import diagnostics

                    try:
                        with (folder / (jid + ".log")).open("rb") as log:
                            size = log.seek(0, os.SEEK_END)
                            log.seek(max(0, size - 65_536))
                            job["diagnostics"] = diagnostics(log.read().decode(errors="replace"))
                    except FileNotFoundError:
                        pass
                save_json(path, job)
                self.audit("finished", project, job=jid, status=result, exit_code=exit_code)
                _, _, guard = self.active.pop(project)
                guard.close()
            CLIENT.reset(client_context)

    @staticmethod
    def capture(proc, log, deadline, cancelled, work):
        next_storage_check = time.monotonic() + 2
        with selectors.DefaultSelector() as select:
            select.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if cancelled.is_set():
                    return "cancelled", None
                if time.monotonic() >= deadline:
                    return "timeout", None
                if time.monotonic() >= next_storage_check:
                    try:
                        check_workspace_size(work)
                    except ValueError:
                        return "storage_limit", None
                    next_storage_check = time.monotonic() + 2
                if not select.select(0.15):
                    continue
                data = os.read(proc.stdout.fileno(), min(65_536, MAX_LOG - log.tell() + 1))
                if not data:
                    try:
                        rc = proc.wait(timeout=0.15)
                    except subprocess.TimeoutExpired:
                        continue
                    return ("succeeded" if rc == 0 else "failed"), rc
                remaining = MAX_LOG - log.tell()
                log.write(data[:remaining])
                log.flush()
                if len(data) > remaining:
                    return "log_limit", None

    def close(self):
        with self.lock:
            self.closing = True
            for _, cancelled, _ in self.active.values():
                cancelled.set()
        self.pool.shutdown(wait=True)
        for _, _, guard in self.active.values():
            guard.close()
        self.handler.close()
        self.instance.close()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--sandbox":
        raise SystemExit("Run agentrelay_mcp.py to start the Chat endpoint")
    launch_sandbox(sys.argv[2])
