"""Optional dashboard notification journal. Harness records remain authoritative."""

from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import wraps
import json
import logging
import os
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
import threading

ACTOR = ContextVar("dashboard_actor", default="system")
LOG = logging.getLogger(__name__)
QUEUE_LIMIT = 1000
MAX_ROWS = 200_000
MAX_AGE = timedelta(days=30)


def mcp_tool(fn):
    """Mark the existing MCP entry point without changing its tool signature."""
    @wraps(fn)
    def call(*args, **kwargs):
        token = ACTOR.set("chatgpt-mcp")
        try:
            return fn(*args, **kwargs)
        finally:
            ACTOR.reset(token)
    return call


class EventJournal:
    def __init__(self, state: Path):
        folder = Path(state) / "dashboard"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
            raise ValueError("Unsafe dashboard state directory")
        self.path = folder / "events.db"
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_uid != os.getuid() or self.path.stat().st_mode & 0o077:
                raise ValueError("Unsafe dashboard event file")
        else:
            os.close(fd)
        self.lock = threading.Lock()
        self.subscribers = {}
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    project TEXT NOT NULL,
                    type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    node TEXT,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_task_seq ON events(task_id, seq);
                CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
            """)

    def _connect(self):
        return _Database(self.path)

    def append(self, task_id, project, type, actor, node=None, payload=None):
        encoded = json.dumps({} if payload is None else payload, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > 8192:
            raise ValueError("Dashboard event payload exceeds 8 KiB")
        now = datetime.now(timezone.utc)
        with self.lock:
            with self._connect() as db:
                cursor = db.execute(
                    "INSERT INTO events(ts,task_id,project,type,actor,node,payload) VALUES (?,?,?,?,?,?,?)",
                    (now.isoformat(), task_id, project, type, actor, node, encoded),
                )
                seq = cursor.lastrowid
                db.execute("DELETE FROM events WHERE ts < ?", ((now - MAX_AGE).isoformat(),))
                db.execute("DELETE FROM events WHERE seq <= ?", (seq - MAX_ROWS,))
            for queue, match in list(self.subscribers.items()):
                if match is not None and match != task_id:
                    continue
                try:
                    queue.put_nowait(seq)
                except Full:
                    self._disconnect(queue)
        return seq

    def read_after(self, seq, task_id=None, limit=500):
        if type(seq) is not int or seq < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("Invalid dashboard event cursor or limit")
        sql = "SELECT * FROM events WHERE seq > ?"
        args = (seq,)
        if task_id is not None:
            sql += " AND task_id = ?"
            args += (task_id,)
        with self._connect() as db:
            rows = [dict(row) for row in db.execute(sql + " ORDER BY seq LIMIT ?", (*args, limit))]
        for row in rows:
            row["payload"] = json.loads(row["payload"])
        return rows

    def last_seq(self):
        with self._connect() as db:
            return db.execute("SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name='events'), 0)").fetchone()[0]

    def last_state_seq(self, task_id, through):
        with self._connect() as db:
            return db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events "
                "WHERE task_id=? AND seq<=? AND type='task.state_changed'",
                (task_id, through),
            ).fetchone()[0]

    def min_seq(self):
        with self._connect() as db:
            return db.execute("SELECT COALESCE(MIN(seq), 0) FROM events").fetchone()[0]

    def subscribe(self, task_id=None):
        queue = Queue(maxsize=QUEUE_LIMIT)
        with self.lock:
            self.subscribers[queue] = task_id
        return queue

    def unsubscribe(self, queue):
        with self.lock:
            if queue in self.subscribers:
                self._disconnect(queue)

    def _disconnect(self, queue):
        del self.subscribers[queue]
        while True:
            try:
                queue.get_nowait()
            except Empty:
                break
        queue.put_nowait(None)


class _Database:
    """Close the per-operation SQLite connection after commit or rollback."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        try:
            return self.db.__exit__(*exc)
        finally:
            self.db.close()


class EventPublisher:
    """Transfer committed changes off the Harness worker threads."""

    def __init__(self, journal):
        self.journal = journal
        self.pending = Queue(maxsize=4096)
        self.job_owners = {}
        self.worker = threading.Thread(target=self._write, daemon=True, name="dashboard-event-writer")
        self.worker.start()

    def publish(self, task_id, project, kind, node=None, payload=None):
        try:
            self.pending.put_nowait((task_id, project, kind, ACTOR.get(), node, payload))
        except Full:
            LOG.warning("Dashboard notification queue full; clients must refresh snapshots")

    def _write(self):
        while True:
            event = self.pending.get()
            try:
                if event is None:
                    return
                self.journal.append(*event)
            except Exception:
                LOG.warning("Dashboard event append failed; clients must refresh snapshots")
            finally:
                self.pending.task_done()

    def close(self):
        try:
            self.pending.put(None, timeout=1)
        except Full:
            return
        self.worker.join(timeout=1)

    def observe(self, resource, before, after, linked_task=None, workflow_gates=()):
        task_id = linked_task or after.get("execution_task_id") or after["id"]
        project = after["project"]

        def emit(kind, node=None, payload=None):
            self.publish(task_id, project, kind, node, payload)

        if resource == "task":
            execution = after.get("execution", {})
            previous = before.get("execution", {})
            if not before:
                plan = execution.get("plan", {})
                emit("task.created", payload={
                    "goal": after["goal"], "runner": plan.get("runner"),
                    "harness": plan.get("web", {}).get("harness", "codex_oss") if plan.get("runner") == "agent" else None,
                    "model": None, "route_reason": None,
                })
            if previous.get("state") != execution.get("state"):
                emit("task.state_changed", payload={"from": previous.get("state"), "to": execution["state"], "reason": execution.get("reason", "")})
            _step_events(emit, "acceptance", before.get("steps", []), after["steps"], lambda index, step: index)
            return
        node = {"agent": "agent:" + (after.get("backend") or "codex_oss"), "workflow": "workflow", "job": "job:" + after["id"]}[resource]
        if before.get("status") != after["status"]:
            emit("node.state_changed", node, {"from": before.get("status"), "to": after["status"]})
        if resource == "workflow":
            _step_events(emit, "workflow", before.get("steps", []), after["steps"], lambda index, step: step["id"])
            previous = {step["id"]: step for step in before.get("steps", [])}
            steps = {step["id"]: step for step in after["steps"]}
            for index, gate in enumerate(workflow_gates, 1):
                step = steps[gate]
                if (step.get("job_id") and "exit_code" in step
                        and "exit_code" not in previous.get(gate, {})):
                    emit("acceptance.result", "acceptance", {
                        "index": index, "total": len(workflow_gates),
                        "passed": step["status"] == "succeeded" and step["exit_code"] == 0,
                        "job_id": step["job_id"], "exit_code": step["exit_code"],
                    })
        if resource == "agent" and isinstance(after.get("work_order"), dict):
            if after["status"] == "review_pending" and before.get("status") != "review_pending":
                emit("candidate.ready", "review", {
                    "candidate_sha256": after["candidate_sha256"],
                    "changed_files": [{"path": path, "sha256": change["after"]} for path, change in sorted(after["changes"].items())],
                })
            if after.get("review") and not before.get("review"):
                emit("approval.granted", "review", {"reviewed_sha256": after["review"]["candidate_sha256"]})
            if before.get("candidate_sha256") and not after.get("candidate_sha256"):
                emit("approval.invalidated", "review", {"reason": "candidate cleared on resume"})
            elif before.get("status") == "review_pending" and after["status"] == "cancelled":
                emit("approval.invalidated", "review", {"reason": "candidate cancelled"})


def _step_events(emit, prefix, before, after, key):
    previous = {key(i, step): step["status"] for i, step in enumerate(before, 1)}
    for i, step in enumerate(after, 1):
        step_id = key(i, step)
        if previous.get(step_id) != step["status"]:
            emit("node.state_changed", f"{prefix}:{step_id}", {"from": previous.get(step_id), "to": step["status"]})
