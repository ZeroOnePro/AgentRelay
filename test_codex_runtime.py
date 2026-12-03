import hashlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import codex_runtime as c

class CodexRuntimeTests(unittest.TestCase):
    def test_local_only_flags(self):
        a=c.codex_args("qwen3.6:35b-a3b-coding-mtp-q4_K_M")
        self.assertIn("--oss",a); self.assertIn("ollama",a)
        self.assertIn("workspace-write",a); self.assertEqual(a[-1],"-")
        for m in ("gpt-5","qwen-cloud","qwen-remote","qwen;sh"):
            with self.assertRaises(ValueError): c.codex_args(m)
    def test_exact_resume(self):
        sid="01234567-1234-1234-1234-123456789abc"
        a=c.codex_args("qwen3.6",sid,True)
        self.assertEqual(a[-3:],["resume",sid,"-"])
        self.assertIn("read-only",a)
        with self.assertRaises(ValueError): c.codex_args("qwen3.6","--last")
    def fixture(self,root,script):
        p=root/"launcher";p.write_text("#!/usr/bin/python3\n"+script);p.chmod(0o700)
        work=root/"work";work.mkdir()
        state=root/"state";state.mkdir()
        return {"enabled":True,"launcher":str(p),"launcher_sha256":hashlib.sha256(p.read_bytes()).hexdigest()},work,state
    def test_success_and_prompt_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),'''
import json,sys,os
assert "OPENAI_API_KEY" not in os.environ
assert "--oss" in sys.argv and "ollama" in sys.argv
assert sys.stdin.read()=="test"
print(json.dumps({"type":"thread.started","thread_id":"01234567-1234-1234-1234-123456789abc"}))
print(json.dumps({"type":"turn.completed"}))
''')
            r=c.run(cfg,"qwen3.6",w,s,"test",time.time()+10,lambda:False)
            self.assertEqual(r["status"],"succeeded")
            self.assertEqual(r["events"],2)
            self.assertFalse(list(s.glob("prompt-*")))
    def test_exit_zero_without_completion_is_failure(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"print('not an event')")
            self.assertEqual(c.run(cfg,"qwen3.6",w,s,"test",time.time()+10,lambda:False)["status"],"failed")
    def test_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"import time; time.sleep(30)")
            r=c.run(cfg,"qwen3.6",w,s,"test",time.time()+.3,lambda:False)
            self.assertEqual(r["status"],"timeout")
            self.assertFalse(list(s.glob("prompt-*")))
    def test_changed_launcher_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"pass")
            Path(cfg["launcher"]).write_text("changed")
            with self.assertRaises(ValueError): c.launcher_path(cfg)
    def test_unapproved_launcher(self):
        with self.assertRaises(ValueError): c.launcher_path({})
    def test_context_errors_require_an_idle_known_session(self):
        for message, active, expected in (
            ("Your input exceeds the context window", False, "context_exhausted"),
            ("Your input exceeds the context window", True, "failed"),
            ("Context window exceeded: permission denied", False, "permission_denied"),
            ("Context window exceeded: no space left on device", False, "resource_limit"),
        ):
            with self.subTest(message=message, active=active), tempfile.TemporaryDirectory() as d:
                events = [
                    {"type": "thread.started", "thread_id": "01234567-1234-1234-1234-123456789abc"},
                    {"type": "turn.failed", "error": {"message": message}},
                ]
                if active:
                    events.insert(1, {"type": "item.started", "item": {"id": "tool", "type": "command_execution"}})
                cfg, work, state = self.fixture(Path(d), f"import json, sys\nfor e in {events!r}: print(json.dumps(e))\nsys.exit(1)")
                deadline = time.time() + 10
                budget = c.ProgressBudget(deadline, 10, 20, 60, 100, 50, lambda: "initial", [])
                sessions = []
                r = c.run(cfg, "qwen-test", work, state, "test", deadline, lambda: False,
                          budget=budget, on_session=sessions.append)
                self.assertEqual(r["status"], expected, r)
                self.assertEqual(r["safe_retry"], expected == "context_exhausted")
                self.assertEqual(sessions, [r["session_id"]])

    def test_cancellation_and_log_cap_never_resume(self):
        for cancel, log_cap in ((True, c.MAX_EVENTS), (False, 120)):
            with self.subTest(cancel=cancel), tempfile.TemporaryDirectory() as d:
                cfg, work, state = self.fixture(Path(d), "print('x'*500)")
                deadline = time.time() + 10
                budget = c.ProgressBudget(deadline, 10, 20, 60, 100, 50, lambda: "initial", [])
                with patch.object(c, "MAX_EVENTS", log_cap):
                    result = c.run(cfg, "qwen-test", work, state, "test", deadline, lambda: cancel, budget=budget)
                self.assertEqual(result["status"], "cancelled" if cancel else "log_limit")
                self.assertFalse(result.get("safe_retry"))

    def test_progress_extends_both_windows_and_hard_caps_hold(self):
        state = ["initial"]
        command = {"type": "command_execution", "command": "echo x", "exit_code": 0}
        with patch.object(c.time, "time", return_value=9) as clock:
            budget = c.ProgressBudget(10, 10, 1, 23, 3, 50, lambda: state[0], [])
            state[0] = "edit-1"
            budget.observe(command)
            self.assertIsNone(budget.stop_reason())
            self.assertEqual(budget.step_limit, 2)
            clock.return_value = 10
            self.assertIsNone(budget.stop_reason())
            self.assertEqual(budget.deadline, 20)
            clock.return_value = 18
            state[0] = "edit-2"
            budget.observe(command)
            self.assertIsNone(budget.stop_reason())
            clock.return_value = 20
            self.assertIsNone(budget.stop_reason())
            self.assertEqual(budget.deadline, 23)
            budget.observe(command)
            self.assertEqual(budget.stop_reason(), "hard_step_limit")
            clock.return_value = 23
            self.assertEqual(budget.stop_reason(), "hard_time_limit")

    def test_repeat_detection_uses_result_and_scope(self):
        state = ["initial"]
        make = lambda: c.ProgressBudget(time.time() + 60, 60, 20, 180, 100, 50, lambda: state[0], [["check"]])
        check = {"type": "command_execution", "command": "/bin/bash -lc check", "exit_code": 0}
        budget = make()
        for _ in range(4):
            budget.observe(check)
        self.assertEqual(budget.progress, 1)
        self.assertIsNone(budget.stop_reason())
        for command in ["build", "make", "compile"]:
            budget.observe({"type": "command_execution", "command": command, "status": "failed", "exit_code": 1,
                            "aggregated_output": "Compile error at line 29"})
        self.assertEqual(budget.stop_reason(), "repeated_failure")
        budget = make()
        for version in ["v1", "v2", "v3"]:
            state[0] = version
            budget.observe({"type": "command_execution", "command": "build", "status": "failed",
                            "exit_code": 1, "aggregated_output": "Compile error at line 29"})
        self.assertEqual(budget.progress, 3)
        self.assertIsNone(budget.stop_reason())
        state[0] = "initial"
        budget.observe(check | {"command": "unrelated"})
        self.assertEqual(budget.progress, 3)

    def test_no_progress_stops_at_soft_boundary(self):
        budget = c.ProgressBudget(time.time() + 60, 60, 2, 180, 100, 50, lambda: "initial", [])
        for _ in range(2):
            budget.observe({"type": "command_execution", "command": "ls", "exit_code": 0})
        self.assertEqual(budget.stop_reason(), "no_progress")

if __name__=="__main__": unittest.main()
