"""Opt-in Windows host runner prototype: fixed read-only actions, never remote shell."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

# This module is not an MCP endpoint. Invoke only from a trusted local supervisor.
# No caller-controlled PowerShell text, paths, switches or environment.
OPERATIONS = {
    "disk_usage": "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,Size,FreeSpace | ConvertTo-Json -Compress",
    "task_summary": "Get-ScheduledTask | Select-Object TaskName,TaskPath,State | ConvertTo-Json -Compress",
    "package_inventory": r"Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue | Where-Object DisplayName | Select-Object DisplayName,DisplayVersion,Publisher | ConvertTo-Json -Compress",
}
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_PAGE_BYTES = 32 * 1024
TERMINAL = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}

class WindowsHostJobs:
    def __init__(self, spool: Path):
        # The supervisor must supply its own protected local state directory.
        self.spool = Path(spool)
        self.spool.mkdir(parents=True, exist_ok=True)
        if self._link(self.spool) or not self.spool.is_dir():
            raise ValueError("Invalid spool")

    @staticmethod
    def _link(path: Path) -> bool:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()

    def _dir(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("Invalid job ID")
        path = self.spool / job_id
        if self._link(path) or not path.is_dir():
            raise ValueError("Unknown job")
        return path

    def _save(self, path: Path, data: dict) -> None:
        tmp = path / (uuid.uuid4().hex + ".tmp")
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path / "status.json")

    def submit(self, operation: str, timeout_seconds: int = 60) -> dict:
        if operation not in OPERATIONS:
            raise ValueError("Operation not allowed")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError("Invalid timeout")
        job_id = uuid.uuid4().hex
        path = self.spool / job_id
        path.mkdir()
        data = {"id": job_id, "operation": operation, "state": "QUEUED",
                "timeout_seconds": timeout_seconds, "created_at": time.time()}
        self._save(path, data)
        return data

    def status(self, job_id: str) -> dict:
        path = self._dir(job_id) / "status.json"
        if self._link(path) or not path.is_file() or path.stat().st_size > 32768:
            raise ValueError("Invalid job record")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("id") != job_id or data.get("operation") not in OPERATIONS:
            raise ValueError("Invalid job record")
        timeout = data.get("timeout_seconds")
        if type(timeout) is not int or not 1 <= timeout <= 120:
            raise ValueError("Invalid job timeout")
        return data

    def cancel(self, job_id: str) -> dict:
        path = self._dir(job_id)
        data = self.status(job_id)
        if data["state"] not in TERMINAL:
            (path / "cancel").touch(exist_ok=True)
        return self.status(job_id)

    def _command(self, operation: str) -> list[str]:
        if os.name != "nt":
            raise RuntimeError("Native Windows local runner required")
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        prefix = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        return [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prefix + OPERATIONS[operation]]

    def run(self, job_id: str) -> dict:
        path = self._dir(job_id)
        # Exclusive claim: never run a job twice, including after a crash.
        data = self.status(job_id)
        with (path / "claimed").open("x"):
            pass
        if data["state"] != "QUEUED":
            raise ValueError("Job not queued")
        data.update(state="RUNNING", started_at=time.time())
        self._save(path, data)
        proc = None
        try:
            if (path / "cancel").exists():
                data.update(state="CANCELLED", exit_code=None)
            else:
                # Fixed read-only commands. Never inherit stdin or use shell=True.
                with (path / "output.log").open("xb") as log:
                    proc = subprocess.Popen(
                        self._command(data["operation"]), stdin=subprocess.DEVNULL,
                        stdout=log, stderr=subprocess.STDOUT, shell=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    deadline = time.monotonic() + data["timeout_seconds"]
                    stop = None
                    while proc.poll() is None:
                        if (path / "cancel").exists():
                            stop = "CANCELLED"
                        elif time.monotonic() >= deadline:
                            stop = "TIMED_OUT"
                        elif os.fstat(log.fileno()).st_size > MAX_LOG_BYTES:
                            stop = "FAILED"
                            data["reason"] = "Output limit exceeded"
                        if stop:
                            proc.kill()
                            break
                        time.sleep(0.05)
                    code = proc.wait()
                    if os.fstat(log.fileno()).st_size > MAX_LOG_BYTES:
                        log.truncate(MAX_LOG_BYTES)
                        data["reason"] = "Output limit exceeded"
                        stop = stop or "FAILED"
                    data.update(state=stop or ("SUCCEEDED" if code == 0 else "FAILED"), exit_code=code)
        except Exception as exc:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
            # No raw environment, command line or exception details in remote-visible status.
            data.update(state="FAILED", exit_code=None, reason=type(exc).__name__)
        data["finished_at"] = time.time()
        data["completion_event"] = {"id": job_id, "state": data["state"], "at": data["finished_at"]}
        self._save(path, data)
        return data

    def logs(self, job_id: str, offset: int = 0, limit: int = MAX_PAGE_BYTES) -> dict:
        path = self._dir(job_id)
        if type(offset) is not int or not 0 <= offset <= MAX_LOG_BYTES:
            raise ValueError("Invalid offset")
        if type(limit) is not int or not 4 <= limit <= MAX_PAGE_BYTES:
            raise ValueError("Invalid limit")
        if self.status(job_id)["state"] not in TERMINAL:
            raise ValueError("Logs available after completion")
        log = path / "output.log"
        if not log.exists():
            return {"text": "", "next_offset": offset, "eof": True}
        with log.open("rb") as f:
            f.seek(offset)
            data = f.read(limit)
            # Align next byte offset on a UTF-8 boundary; reject binary/invalid text.
            if b"\0" in data:
                raise ValueError("Binary output")
            try:
                content = data.decode("utf-8")
            except UnicodeDecodeError as e:
                if e.reason != "unexpected end of data" or e.start == 0:
                    raise ValueError("Invalid UTF-8 log") from e
                data = data[:e.start]
                content = data.decode("utf-8")
            next_offset = offset + len(data)
            size = os.fstat(f.fileno()).st_size
            return {"text": content, "next_offset": next_offset, "eof": next_offset >= size}

    def serve_once(self) -> int:
        # Local operator starts this worker explicitly, as the ordinary Windows user.
        # Never retry an ambiguously interrupted job.
        count = 0
        for path in sorted(self.spool.iterdir())[:512]:
            if not re.fullmatch(r"[0-9a-f]{32}", path.name) or self._link(path) or not path.is_dir():
                continue
            try:
                data = self.status(path.name)
                if data["state"] == "QUEUED" and not (path / "claimed").exists():
                    self.run(path.name)
                    count += 1
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return count

    def serve(self) -> None:
        if os.name != "nt":
            raise RuntimeError("Native Windows local runner required")
        while True:
            self.serve_once()
            time.sleep(1)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("serve")
    submit = sub.add_parser("submit")
    submit.add_argument("operation", choices=sorted(OPERATIONS))
    submit.add_argument("--timeout", type=int, default=60)
    for action in ("run", "status", "cancel", "logs"):
        p = sub.add_parser(action)
        p.add_argument("job_id")
        if action == "logs":
            p.add_argument("--offset", type=int, default=0)
            p.add_argument("--limit", type=int, default=MAX_PAGE_BYTES)
    args = parser.parse_args()
    jobs = WindowsHostJobs(args.spool)
    if args.action == "serve":
        jobs.serve()
        return
    if args.action == "submit":
        result = jobs.submit(args.operation, args.timeout)
    elif args.action == "logs":
        result = jobs.logs(args.job_id, args.offset, args.limit)
    else:
        result = getattr(jobs, args.action)(args.job_id)
    print(json.dumps(result, ensure_ascii=True))

if __name__ == "__main__":
    main()
