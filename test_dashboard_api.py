import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard_auth
import dashboard_events
from dashboard_graph import Snapshots, map_state
import server as harness
import test_codex_controller

try:
    import httpx
    from dashboard_api import Listener, build_app, dashboard_port
except ImportError:
    httpx = None


class DashboardAuthTests(unittest.TestCase):
    def test_token_revoke_invalidates_open_session(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            token = dashboard_auth.create_token(root)
            path = root / "dashboard" / "token.sha256"
            self.assertEqual(path.read_text(), dashboard_auth.digest(token))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            sessions = dashboard_auth.Sessions(root)
            status, key = sessions.login(token)
            self.assertEqual(status, 200)
            self.assertTrue(sessions.get(key)["csrf_token"])
            dashboard_auth.revoke_token(root)
            self.assertIsNone(sessions.get(key))

    def test_unrecognized_persisted_state_is_rejected(self):
        with self.assertRaises(KeyError):
            map_state("made_up")


@unittest.skipIf(httpx is None, "MCP runtime packages unavailable")
class DashboardHTTPTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_codex_controller.ControllerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.journal = dashboard_events.EventJournal(self.state)
        self.token = dashboard_auth.create_token(self.state)
        self.task = harness.create_task("Demo", "Check dashboard", ["Check"])
        with socket.socket() as server_socket:
            server_socket.bind(("127.0.0.1", 0))
            port = server_socket.getsockname()[1]
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=4)
        self.addCleanup(self.client.close)
        self.listener = Listener(build_app(harness, self.journal, self.state, self.state / "static", port), port)
        self.addCleanup(self.listener.close)
        deadline = time.monotonic() + 4
        while not self.listener.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.listener.server.started)

    def login(self):
        result = self.client.post("/api/v1/login", json={"token": self.token})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("HttpOnly", result.headers["Set-Cookie"])
        self.assertIn("SameSite=strict", result.headers["Set-Cookie"])
        return result

    def test_local_login_ticket_requires_origin_and_can_only_be_used_once(self):
        ticket = dashboard_auth.issue_login_ticket(self.state)
        origin = {"Origin": str(self.client.base_url).rstrip("/")}
        url = "/api/v1/open"
        self.assertEqual(self.client.post(url, json={"ticket": ticket}).status_code, 403)
        first = self.client.post(url, json={"ticket": ticket}, headers=origin)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertIn("HttpOnly", first.headers["Set-Cookie"])
        self.assertEqual(self.client.get("/api/v1/session").status_code, 200)
        self.assertEqual(self.client.post(url, json={"ticket": ticket}, headers=origin).status_code, 401)

    def test_dynamic_listener_default_and_validation(self):
        self.assertIsNone(dashboard_port({}, 8769))
        self.assertIsNone(dashboard_port({"dashboard": {"enabled": False}}, 8769))
        self.assertEqual(dashboard_port({"dashboard": {"enabled": True}}, 8769), 8770)
        with self.assertRaises(ValueError):
            dashboard_port({"dashboard": {"enabled": True, "bind": "0.0.0.0"}}, 8769)
        with self.assertRaises(ValueError):
            dashboard_port({"dashboard": {"enabled": True, "port": 8769}}, 8769)

    def test_unauthenticated_rate_limit_and_response_headers(self):
        response = self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 401)
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        codes = [self.client.post("/api/v1/login", json={"token": "wrong"}).status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])

    def test_session_and_logout_guard_command_routes(self):
        self.login()
        self.assertTrue(self.client.get("/api/v1/session").json()["csrf_token"])
        self.assertEqual(self.client.post("/api/v1/tasks", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/session").status_code, 401)

    def test_native_snapshot_and_candidate_use_controller(self):
        order = self.fixture.order()
        task = harness.execute_task("Demo", order["goal"], "phase2-test", "agent", codex_order=order)
        harness.execution_tick(task["id"])
        self.fixture.join()
        harness.execution_tick(task["id"])
        self.login()
        url = f"/api/v1/tasks/{task['id']}"
        snapshot = self.client.get(url).json()
        persisted = harness.invoke_capability("task.status", {"task_id": task["id"]})
        self.assertEqual(snapshot["task"]["state"], persisted["execution"]["state"])
        self.assertEqual((snapshot["acceptance"]["passed"], snapshot["acceptance"]["total"]), (1, 1))
        self.assertEqual([n["id"] for n in snapshot["nodes"] if n["kind"] == "agent"], ["agent:codex_oss"])
        agents = self.client.get("/api/v1/agents?project=Demo").json()["agents"]
        self.assertEqual([a["id"] for a in agents if a["registered"]], ["codex_oss"])
        self.assertEqual(self.client.get(url + "/candidate/file", params={"path": "../app.py"}).status_code, 400)
        candidate = self.client.get(url + "/candidate/file", params={"path": "app.py"}).json()
        self.assertEqual(candidate["text"], "value = 2\n")
        self.assertEqual(candidate["before_text"], "value = 1\n")
        (self.fixture.project / "app.py").write_text("value = 3\n")
        changed = self.client.get(url + "/candidate/file", params={"path": "app.py"}).json()
        self.assertIsNone(changed["before_text"])
        with patch.object(harness, "ACTIVE_WEIGHT", 1):
            usage = self.client.get("/api/v1/health").json()["worker_usage"]
        self.assertEqual(usage, {"active_weight": 1, "worker_slots": harness.WORKERS})
        self.assertEqual(self.client.get(url + "/logs", params={"job_id": "outside"}).status_code, 400)

    def test_conversation_and_provider_endpoints(self):
        self.assertEqual(self.client.get("/api/v1/providers?project=Demo").status_code, 401)
        self.login()
        csrf = self.client.get("/api/v1/session").json()["csrf_token"]
        headers = {"Origin": str(self.client.base_url).rstrip("/"), "X-CSRF-Token": csrf}
        providers = self.client.get("/api/v1/providers?project=Demo").json()["providers"]
        by_id = {p["id"]: p for p in providers}
        self.assertIn("gpt", by_id)
        self.assertTrue(by_id["codex_oss"]["ready"])
        self.assertFalse(by_id["ollama"]["ready"])
        self.assertFalse(by_id["claude_code"]["ready"])
        cid = "f" * 32
        answer = {"action": "answer", "answer": "Stored reply", "tool": "", "instruction": "",
                  "difficulty": "small", "intent": "edit", "steps": [], "reason": "", "worker_capability": ""}
        with patch("dashboard_commands.Chat.gpt_generate", return_value=answer):
            result = self.client.post("/api/v1/chat", headers=headers, json={
                "project": "Demo", "message": "hello", "conversation_id": cid})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["conversation_revision"], 1)
        recovered = self.client.get("/api/v1/conversations/" + cid, params={"project": "Demo"})
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["messages"], [{"role": "user", "text": "hello"},
                                                       {"role": "assistant", "text": "Stored reply"}])
        self.assertFalse(list(harness.execution_records("Demo")))

    def event_lines(self, after, n):
        self.login()
        with self.client.stream("GET", "/api/v1/events",
                                params={"task_id": self.task["id"]}, headers={"Last-Event-ID": str(after)}) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["X-Accel-Buffering"], "no")
            events = []
            for line in response.iter_lines():
                if line.startswith(("id:", "event:")):
                    events.append(line)
                    if len(events) == n:
                        return events
        return events

    def append(self):
        return self.journal.append(self.task["id"], "Demo", "task.state_changed", "system")

    def test_sse_replays_events_after_last_event_id(self):
        for _ in range(3):
            self.append()
        self.assertEqual(self.event_lines(1, 4),
                         ["id: 2", "event: task.state_changed", "id: 3", "event: task.state_changed"])

    def test_sse_stale_cursor_requests_resync(self):
        with patch.object(dashboard_events, "MAX_ROWS", 2):
            for _ in range(5):
                self.append()
        self.assertEqual(self.event_lines(1, 2), ["id: 5", "event: resync"])
