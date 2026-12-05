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
# Mutations are fixed package IDs, never caller-supplied PowerShell or arguments.
# The unattended worker cannot execute them. Only a local interactive approval
# process with an exact request digest may run them.
MUTATIONS = {
    "remove_bonjour_print_services": "Apple.BonjourPrintServices",
    "remove_usbipd": "dorssel.usbipd-win",
}
ALL_OPERATIONS = set(OPERATIONS) | set(MUTATIONS)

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
        if operation not in ALL_OPERATIONS:
            raise ValueError("Operation not allowed")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError("Invalid timeout")
        job_id = uuid.uuid4().hex
        path = self.spool / job_id
        path.mkdir()
        data = {"id": job_id, "operation": operation, "state": "APPROVAL_REQUIRED" if operation in MUTATIONS else "QUEUED",
                "timeout_seconds": timeout_seconds, "created_at": time.time()}
        self._save(path, data)
        return data

    def status(self, job_id: str) -> dict:
        path = self._dir(job_id) / "status.json"
        if self._link(path) or not path.is_file() or path.stat().st_size > 32768:
            raise ValueError("Invalid job record")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("id") != job_id or data.get("operation") not in ALL_OPERATIONS:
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
        if operation in MUTATIONS:
            # Resolve only the Microsoft App Installer's packaged winget, not PATH.
            package = MUTATIONS[operation]
            script = (
                "$p=Get-AppxPackage -Name Microsoft.DesktopAppInstaller | Select-Object -First 1; "
                "if (!$p -or !$p.InstallLocation) { throw 'App Installer unavailable' }; "
                "$w=Join-Path $p.InstallLocation 'winget.exe'; "
                "if (!(Test-Path -LiteralPath $w -PathType Leaf)) { throw 'winget unavailable' }; "
                "& $w uninstall --id '" + package + "' --exact --silent --disable-interactivity; exit $LASTEXITCODE"
            )
        else:
            script = OPERATIONS[operation]
        return [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prefix + script]

    def request_digest(self, job_id: str) -> str:
        import hashlib
        data = self.status(job_id)
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=True,
            separators=(",", ":")).encode("ascii")).hexdigest()

    def approve_local(self, job_id: str, expected_digest: str) -> dict:
        import sys
        if os.name != "nt" or not sys.stdin.isatty():
            raise PermissionError("Interactive native Windows operator required")
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise PermissionError("Administrator must explicitly launch the local approval command")
        data = self.status(job_id)
        if data["operation"] not in MUTATIONS or data["state"] != "APPROVAL_REQUIRED":
            raise ValueError("Job not awaiting local approval")
        actual = self.request_digest(job_id)
        if expected_digest != actual:
            raise ValueError("Reviewed request changed")
        print("Fixed package removal:", MUTATIONS[data["operation"]], "request:", actual)
        if input("Type the full request digest to approve: ").strip() != actual:
            raise PermissionError("Local approval declined")
        return self.run(job_id, local_approval=actual)

    def run(self, job_id: str, *, local_approval: str | None = None) -> dict:
        path = self._dir(job_id)
        # Exclusive claim: never run a job twice, including after a crash.
        data = self.status(job_id)
        mutation = data["operation"] in MUTATIONS
        if mutation:
            if (data["state"] != "APPROVAL_REQUIRED" or not local_approval
                    or local_approval != self.request_digest(job_id)):
                raise PermissionError("Exact local approval required")
        elif data["state"] != "QUEUED":
            raise ValueError("Job not queued")
        with (path / "claimed").open("x"):
            pass
        data.update(state="RUNNING", started_at=time.time())
        if mutation:
            data["approved_request_sha256"] = local_approval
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
                if data["state"] == "APPROVAL_REQUIRED" and (path / "cancel").exists():
                    with (path / "claimed").open("x"):
                        pass
                    data.update(state="CANCELLED", exit_code=None, finished_at=time.time())
                    data["completion_event"] = {"id":path.name,"state":"CANCELLED","at":data["finished_at"]}
                    self._save(path,data)
                    count += 1
                elif data["state"] == "QUEUED" and data["operation"] in OPERATIONS and not (path / "claimed").exists():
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
    submit.add_argument("operation", choices=sorted(ALL_OPERATIONS))
    approve = sub.add_parser("approve")
    approve.add_argument("job_id")
    approve.add_argument("digest")
    inspect = sub.add_parser("review")
    inspect.add_argument("job_id")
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
    if args.action == "approve":
        result = jobs.approve_local(args.job_id, args.digest)
    elif args.action == "review":
        result = {"request": jobs.status(args.job_id), "sha256": jobs.request_digest(args.job_id)}
    elif args.action == "submit":
        result = jobs.submit(args.operation, args.timeout)
    elif args.action == "logs":
        result = jobs.logs(args.job_id, args.offset, args.limit)
    else:
        result = getattr(jobs, args.action)(args.job_id)
    print(json.dumps(result, ensure_ascii=True))

if __name__ == "__main__":
    main()
