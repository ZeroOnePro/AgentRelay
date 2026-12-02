"""Upstream Codex OSS process adapter. No model loop or cloud fallback.

The local operator must install and pin an isolated launcher. The launcher
must provide a disposable workspace, an isolated CODEX_HOME, and access
only to the approved local Ollama inference endpoint. It must not expose
host credentials, network, or the original checkout to Codex.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
import uuid

MODEL = re.compile(r"(?:qwen[a-zA-Z0-9_.:-]{0,94}|[a-z0-9][a-z0-9_.-]{0,63}:codex-ctx32k-[0-9a-f]{16})")
MAX_EVENTS = 8_000_000

def local_model(name):
    if not isinstance(name, str) or not MODEL.fullmatch(name) or any(x in name.lower() for x in ("cloud", "remote", "mlx")):
        raise ValueError("Installed local coding model required")
    return name

def session_id(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("Invalid Codex session ID")
    return value

def launcher_path(policy):
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        raise ValueError("Codex isolation launcher requires local opt-in")
    p = Path(policy.get("launcher", ""))
    expected = policy.get("launcher_sha256", "")
    if not p.is_absolute() or p.is_symlink() or p.resolve() != p or not p.is_file() or not os.access(p, os.X_OK):
        raise ValueError("Pinned local isolation launcher unavailable")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Launcher SHA256 required")
    with p.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("Launcher digest changed; local review required")
    return p

def codex_args(model, resume=None, read_only=False):
    model = local_model(model)
    args = ["exec", "--oss", "--local-provider", "ollama", "--model", model,
            "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
            "--sandbox", "read-only" if read_only else "workspace-write",
            "--skip-git-repo-check", "--json"]
    if resume is not None:
        args += ["resume", session_id(resume)]
    return args + ["-"]

def summarize_events(path):
    result = {"session_id": None, "completed": False, "failed": False, "events": 0}
    with path.open("rb") as f:
        for raw in f:
            try:
                event = json.loads(raw)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            result["events"] += 1
            if kind == "thread.started":
                result["session_id"] = session_id(event["thread_id"])
            elif kind == "turn.completed":
                result["completed"] = True
                result["failed"] = False
            elif kind in ("turn.failed", "error"):
                result["failed"] = True
                result["completed"] = False
    return result

def run(policy, model, work, state, prompt, deadline, cancelled, resume=None, read_only=False):
    """Run a pinned launcher with fixed flags and prompt on stdin.
    The launcher contract is: launcher WORK STATE -- CODEX_ARGS...
    WORK and STATE are task-owned directories, never a live checkout.
    """
    launcher = launcher_path(policy)
    work, state = Path(work), Path(state)
    if not all(p.is_absolute() and p.is_dir() and not p.is_symlink() and p.resolve() == p for p in (work,state)):
        raise ValueError("Task-owned absolute workspace and session directory required")
    if work == state or work in state.parents or state in work.parents:
        raise ValueError("Workspace and private session state must be distinct")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 64000:
        raise ValueError("Invalid bounded prompt")
    if cancelled() or time.time() >= deadline:
        return {"status":"cancelled" if cancelled() else "timeout"}
    # The locally reviewed launcher owns isolation and translates these
    # arguments to an installed native Codex CLI. Never invoke a shell.
    argv = [str(launcher), str(work), str(state), "--", *codex_args(model,resume,read_only)]
    log = state / ("events-" + uuid.uuid4().hex + ".jsonl")
    request = state / ("prompt-" + uuid.uuid4().hex)
    env = {"PATH":"/usr/local/bin:/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(state)}
    reason = None
    proc = None
    try:
        with request.open("xb") as f:
            os.chmod(request,0o600)
            f.write(prompt.encode())
        with request.open("rb") as src, log.open("xb") as out:
            os.chmod(log,0o600)
            proc = subprocess.Popen(argv, stdin=src, stdout=out, stderr=subprocess.STDOUT,
                                    env=env, cwd=state, start_new_session=True)
            while proc.poll() is None:
                if cancelled(): reason = "cancelled"
                elif time.time() >= deadline: reason = "timeout"
                elif log.stat().st_size > MAX_EVENTS: reason = "log_limit"
                if reason:
                    try: os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    break
                time.sleep(.1)
            rc = proc.wait()
            if log.stat().st_size > MAX_EVENTS:
                reason = reason or "log_limit"
                out.truncate(MAX_EVENTS)
        result = summarize_events(log)
        result.update(status=reason or ("succeeded" if rc == 0 and result["completed"] and not result["failed"] else "failed"), exit_code=rc, log=log.name)
        return result
    finally:
        if proc is not None and proc.poll() is None:
            try: os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
        request.unlink(missing_ok=True)
