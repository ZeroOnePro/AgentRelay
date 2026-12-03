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
import shlex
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

TOOL_ITEMS = {"command_execution", "file_change", "mcp_tool_call", "web_search"}
CONTEXT_ERROR = re.compile(r"context (?:window|length).{0,80}(?:exceed|exhaust|too (?:long|large)|full|limit)|(?:exceed|maximum).{0,60}context (?:window|length)|context_length_exceeded", re.I)
PERMISSION_ERROR = re.compile(r"permission denied|operation not permitted|approval required|unauthorized|sandbox denied", re.I)
RESOURCE_ERROR = re.compile(r"out of memory|no space left on device|resource temporarily unavailable|disk quota exceeded", re.I)


def command_argv(command):
    try:
        argv = shlex.split(command)
        if len(argv) == 3 and Path(argv[0]).name in {"sh", "bash", "dash", "zsh"} and argv[1] in {"-c", "-lc"}:
            argv = shlex.split(argv[2])
        return tuple(argv)
    except (ValueError, TypeError):
        return ()


class ProgressBudget:
    """Bound a native run using observed scoped edits and declared checks."""
    def __init__(self, deadline, seconds, steps, max_seconds, max_steps, stall_steps, state, checks):
        self.deadline = deadline
        self.hard_deadline = deadline - seconds + min(3 * seconds, max_seconds)
        self.seconds = seconds
        self.step_window = steps
        self.step_limit = steps
        self.max_steps = max_steps
        self.stall_steps = stall_steps
        self.state = state
        self.states = {state()}
        self.checks = {tuple(argv) for argv in checks}
        self.passed = set()
        self.failures = {}
        self.steps = self.last_step = self.progress = self.time_extensions = 0
        self.last_progress = None
        self.step_progress = self.time_progress = 0
        self.repeated = False

    def advance(self):
        self.progress += 1
        self.last_step = self.steps
        self.last_progress = time.time()

    def observe(self, item):
        self.steps += 1
        state = self.state()
        if state is not None and state not in self.states:
            self.states.add(state)
            self.advance()
        if item.get("type") != "command_execution":
            return
        exit_code = item.get("exit_code")
        argv = command_argv(item.get("command", ""))
        if exit_code == 0 and item.get("status") != "failed":
            if state is not None and argv in self.checks and (state, argv) not in self.passed:
                self.passed.add((state, argv))
                self.advance()
            return
        if item.get("status") != "failed" and not isinstance(exit_code, int):
            return
        output = item.get("aggregated_output")
        tail = output[-1600:] if isinstance(output, str) else ""
        # Compare both the attempted command and its observed outcome on the
        # same input state, so equivalent failures under different commands
        # and the same failing strategy with noisy output are both bounded.
        normalized = re.sub(r"\b(?:[0-9a-f]{8,}|[0-9]+)\b", "#", tail.casefold())
        normalized = " ".join(normalized.split())
        outcome = hashlib.sha256(normalized.encode()).hexdigest() if normalized else None
        keys = [("command", state, argv)] if argv else []
        if outcome:
            keys.append(("outcome", state, exit_code, outcome))
        for key in keys:
            self.failures[key] = self.failures.get(key, 0) + 1
            if self.failures[key] >= 3:
                self.repeated = True

    def stop_reason(self, *, terminal=False, acceptance=False):
        now = time.time()
        if now >= self.hard_deadline:
            return "hard_time_limit"
        if not acceptance:
            if self.steps >= self.max_steps:
                return "hard_step_limit"
            if not terminal:
                if self.repeated:
                    return "repeated_failure"
                if self.steps - self.last_step >= self.stall_steps:
                    return "no_progress"
                if self.steps >= self.step_limit:
                    if self.progress == self.step_progress:
                        return "no_progress"
                    self.step_progress = self.progress
                    self.step_limit = min(self.max_steps, self.step_limit + self.step_window)
        if now >= self.deadline:
            if self.progress == self.time_progress or self.last_progress is None or now - self.last_progress > self.seconds / 2:
                return "no_progress" if self.progress else "timeout"
            self.time_progress = self.progress
            self.time_extensions += 1
            self.deadline = min(self.hard_deadline, now + self.seconds)
        return None

    def report(self):
        return {"steps_used": self.steps, "steps_limit": self.step_limit,
                "deadline": self.deadline, "hard_deadline": self.hard_deadline,
                "progress_events": self.progress, "time_extensions": self.time_extensions}


class EventMonitor:
    def __init__(self, path, budget, on_session, resume):
        self.path = path
        self.budget = budget
        self.on_session = on_session
        self.session = resume
        self.offset = 0
        self.active = set()
        self.finished = set()
        self.terminal = False
        self.error = ""

    def read(self, final=False):
        with self.path.open("rb") as log:
            log.seek(self.offset)
            while self.offset < MAX_EVENTS:
                raw = log.readline(MAX_EVENTS - self.offset)
                if not raw or (not final and not raw.endswith(b"\n")):
                    break
                self.offset = log.tell()
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict):
                    self.handle(event)
                if self.budget.steps >= self.budget.max_steps or time.time() >= self.budget.hard_deadline:
                    break

    def handle(self, event):
        kind = event.get("type")
        if kind == "thread.started":
            actual = session_id(event.get("thread_id"))
            if self.session and self.session != actual:
                raise ValueError("Native Codex changed the retained session ID")
            self.session = actual
            self.on_session(actual)
        elif kind == "turn.completed":
            self.terminal = True
            self.error = ""
        elif kind in {"turn.failed", "error"}:
            self.terminal = kind == "turn.failed"
            detail = event.get("error", event)
            message = detail.get("message") if isinstance(detail, dict) else None
            self.error = message[-4000:] if isinstance(message, str) else ""
        elif kind in {"item.started", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in TOOL_ITEMS:
                return
            key = item.get("id")
            if not isinstance(key, str):
                return
            if kind == "item.started":
                self.active.add(key)
            elif key not in self.finished:
                self.active.discard(key)
                self.finished.add(key)
                self.budget.observe(item)

    def failure(self):
        if PERMISSION_ERROR.search(self.error):
            return "permission_denied"
        if RESOURCE_ERROR.search(self.error):
            return "resource_limit"
        if self.session and not self.active and CONTEXT_ERROR.search(self.error):
            return "context_exhausted"
        if self.terminal and not self.active and self.budget.repeated:
            return "repeated_failure"
        return "failed"


def run(policy, model, work, state, prompt, deadline, cancelled, resume=None, read_only=False, *, budget=None, on_session=None):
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
    monitor = EventMonitor(log, budget, on_session or (lambda _: None), resume) if budget else None
    try:
        with request.open("xb") as f:
            os.chmod(request,0o600)
            f.write(prompt.encode())
        with request.open("rb") as src, log.open("xb") as out:
            os.chmod(log,0o600)
            proc = subprocess.Popen(argv, stdin=src, stdout=out, stderr=subprocess.STDOUT,
                                    env=env, cwd=state, start_new_session=True)
            while proc.poll() is None:
                if cancelled():
                    reason = "cancelled"
                elif log.stat().st_size > MAX_EVENTS:
                    reason = "log_limit"
                elif monitor:
                    monitor.read()
                    reason = budget.stop_reason(terminal=monitor.terminal)
                elif time.time() >= deadline:
                    reason = "timeout"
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
        success = rc == 0 and result["completed"] and not result["failed"]
        if monitor and reason is None:
            monitor.read(final=True)
            if cancelled():
                reason = "cancelled"
            elif not success and (failure := monitor.failure()) != "failed":
                reason = budget.stop_reason(terminal=True) or failure
            else:
                reason = budget.stop_reason(terminal=success)
        result.update(status=reason or ("succeeded" if success else "failed"), exit_code=rc, log=log.name)
        if monitor:
            result.update(session_id=monitor.session, budget=budget.report(),
                          safe_retry=reason in {"context_exhausted", "repeated_failure"} and not success
                          and not monitor.active and proc.returncode >= 0
                          and (reason != "repeated_failure" or monitor.terminal))
        return result
    finally:
        if proc is not None and proc.poll() is None:
            try: os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
        request.unlink(missing_ok=True)
