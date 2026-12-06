"""Disposable loopback dashboard using the existing native controller test launcher."""

from pathlib import Path
import json
import logging
import socket
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dashboard_auth
from dashboard_api import Listener, build_app
from dashboard_events import EventJournal, EventPublisher
import server
from test_codex_controller import ControllerTests


def main():
    fixture = ControllerTests()
    fixture.setUp()
    try:
        (fixture.project / "test_value.py").write_text(
            "import unittest\nimport app\n\n"
            "class ValueTest(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(app.value, 2)\n"
        )
        fixture.set_launcher("""
import json
import pathlib
import sys
import time

work = pathlib.Path(sys.argv[1])
print(json.dumps({"type": "thread.started", "thread_id": "12345678-1234-4234-8234-123456789abc"}), flush=True)
time.sleep(1)
(work / "app.py").write_text("value = 2\\n")
print(json.dumps({"type": "turn.completed"}), flush=True)
""")
        def accept(*args):
            result = fixture.accept(*args)
            log = fixture.state / "jobs" / result["id"] / "output.log"
            log.parent.mkdir(parents=True)
            log.write_bytes(b"old log\n".ljust(65536, b".") + b"latest log\n")
            return result

        server._codex_acceptance_job.side_effect = accept
        journal = EventJournal(fixture.state)
        publisher = EventPublisher(journal)
        fixture.addCleanup(publisher.close)
        ticket = dashboard_auth.issue_login_ticket(fixture.state)
        checklist = server.create_task("Demo", "Verify installation", ["Check startup", "Confirm server version"])
        check_job = "a" * 32
        fixture.jobs[check_job] = {"project": "Demo", "status": "succeeded"}
        server.update_task(checklist["id"], checklist["revision"], 0, "passed", [check_job], "")
        def classify(schema, system, data):
            if "file_candidates" in data:
                assert "app.py" in data["file_candidates"]
                return {"paths": ["app.py"]}
            if data["latest"] in {"남은 작업", "남은 작업 말해봐"}:
                return {"action": "remaining", "instruction": "", "reason": "", "difficulty": "small", "intent": "edit", "steps": []}
            return {
                "action": "execute", "instruction": data["latest"], "reason": "프로젝트 변경 요청",
                "difficulty": "small", "intent": "edit", "steps": ["app.py의 value를 2로 바꾼다."],
            }
        gpt = patch("dashboard_commands.Chat.gpt_generate", side_effect=classify)
        gpt.start()
        fixture.addCleanup(gpt.stop)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with patch.object(server, "DASHBOARD_EVENTS", publisher):
            app = build_app(server, journal, fixture.state, ROOT / "dashboard_static", port)
            listener = Listener(app, port)
            stopped = threading.Event()
            enabled = threading.Event()

            def run_ticks():
                while not stopped.wait(.06):
                    if enabled.is_set():
                        for record in server.execution_records("Demo"):
                            server.execution_tick(record["id"])

            ticker = threading.Thread(target=run_ticks)
            ticker.start()
            try:
                until = time.monotonic() + 5
                while not listener.server.started and time.monotonic() < until:
                    time.sleep(.02)
                if not listener.server.started:
                    raise RuntimeError("Dashboard listener did not start")
                logging.getLogger("uvicorn.access").disabled = True
                print(json.dumps({"url": f"http://127.0.0.1:{port}", "ticket": ticket}), flush=True)
                for command in sys.stdin:
                    if command.strip() == "start":
                        enabled.set()
                    if command.strip() == "append":
                        job = next(reversed(fixture.jobs.values()))
                        log = fixture.state / "jobs" / job["id"] / "output.log"
                        task = next(iter(server.execution_records("Demo")))
                        publisher.job_owners[job["id"]] = task["id"]
                        offset = log.stat().st_size
                        with log.open("ab") as output:
                            output.write(b"streamed log\n")
                        server.dashboard_log_extent(job, log, offset)
                    if command.strip() == "verify":
                        print(json.dumps({"source": (fixture.project / "app.py").read_text()}), flush=True)
                    if command.strip() == "stop":
                        break
            finally:
                stopped.set()
                ticker.join(5)
                listener.close()
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
