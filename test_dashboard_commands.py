import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import dashboard_events
import server as harness
import test_dashboard_api


@unittest.skipIf(test_dashboard_api.httpx is None, "MCP runtime packages unavailable")
class DashboardCommandTests(unittest.TestCase):
    def setUp(self):
        test_dashboard_api.DashboardHTTPTests.setUp(self)
        self.publisher = dashboard_events.EventPublisher(self.journal)
        self.addCleanup(self.publisher.close)
        patcher = patch.object(harness, "DASHBOARD_EVENTS", self.publisher)
        patcher.start()
        self.addCleanup(patcher.stop)
        test_dashboard_api.DashboardHTTPTests.login(self)
        csrf = self.client.get("/api/v1/session").json()["csrf_token"]
        self.headers = {"Origin": str(self.client.base_url).rstrip("/"), "X-CSRF-Token": csrf,
                        "Idempotency-Key": "web-test"}

    def body(self):
        order = self.fixture.order()
        order["write_paths"] = [{"path": path, "sha256": digest} for path, digest in order["write_paths"].items()]
        return order | {"project": "Demo", "runner": "agent", "harness": "codex_oss", "route_reason": "Manual choice"}

    def create(self, body=None, headers=None):
        return self.client.post("/api/v1/tasks", json=self.body() if body is None else body,
                                headers=self.headers if headers is None else headers)

    def task_created(self):
        response = self.create()
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["task_id"]

    def snapshot(self, task_id):
        return self.client.get(f"/api/v1/tasks/{task_id}").json()

    def command(self, task_id, kind, version=None, **kwargs):
        version = version or self.snapshot(task_id)["state_version"]
        return self.client.post(f"/api/v1/tasks/{task_id}/commands", headers=self.headers,
                                json={"type": kind, "expected_state_version": version, **kwargs})

    def start(self, task_id):
        harness.execution_tick(task_id)
        self.fixture.join()
        harness.execution_tick(task_id)
        return harness.get_task(task_id)["execution"]["agent_id"]

    def test_authentication_csrf_and_origin(self):
        self.assertEqual(self.create(headers={"Idempotency-Key": "web-test"}).status_code, 403)
        self.assertEqual(self.create(headers=self.headers | {"Origin": "http://127.0.0.1:11"}).status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.create().status_code, 403)

    def test_invalid_order_and_unregistered_runner_create_nothing(self):
        body = self.body()
        del body["interfaces"]
        self.assertEqual(self.create(body).status_code, 422)
        self.assertEqual(self.create(self.body() | {"harness": "claude_code"}).status_code, 422)
        self.assertEqual(list(harness.execution_records("Demo")), [])

    def test_web_acceptance_is_automatic_when_omitted(self):
        body = self.body()
        del body["acceptance"]
        response = self.create(body)
        self.assertEqual(response.status_code, 202, response.text)
        self.start(response.json()["task_id"])
        snapshot = self.snapshot(response.json()["task_id"])
        self.assertEqual(snapshot["task"]["state"], "REVIEW_PENDING")
        self.assertEqual(snapshot["acceptance"]["passed"], 1)
        self.assertEqual(snapshot["acceptance"]["items"][0]["argv"][0], "python3")

    def test_gpt_provenance_requires_the_unchanged_registered_plan(self):
        def generate(_schema, _system, _prompt):
            return {"action": "execute", "intent": "edit", "difficulty": "small",
                    "instruction": "Set app.py to 2", "reason": "Single-file edit", "steps": ["Set the value in app.py."]}
        with patch("dashboard_commands.Chat.gpt_generate", side_effect=generate):
            chat = self.client.post("/api/v1/chat", headers=self.headers,
                                    json={"project": "Demo", "message": "Set app.py to 2"})
        self.assertEqual(chat.status_code, 200, chat.text)
        draft = chat.json()["draft"]
        self.assertEqual(self.create(draft | {"goal": "changed"}).status_code, 409)
        created = self.create(draft)
        self.assertEqual(created.status_code, 202, created.text)
        task = self.snapshot(created.json()["task_id"])
        self.assertEqual(task["task"]["planner"], "gpt")
        self.assertIn("GPT 작업 지시", [node["title"] for node in task["nodes"]])
        self.assertEqual(self.create(draft, self.headers | {"Idempotency-Key": "other-key"}).status_code, 409)
        self.assertEqual(self.create(draft).status_code, 202)

    def test_no_known_verification_returns_a_clear_error(self):
        body = self.body()
        del body["acceptance"]
        body["write_paths"] = []
        body["required_outputs"] = []
        response = self.create(body)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("실행 가능한 프로젝트 검증", response.json()["error"])

    def test_key_replay_only_dispatches_once_and_cannot_change_body(self):
        body = self.body()
        task_id = self.task_created()
        self.assertEqual(self.create(body).json(), {"task_id": task_id})
        self.assertEqual(self.create(body | {"route_reason": "different"}).status_code, 409)
        aid = self.start(task_id)
        self.assertEqual(self.create(body).json(), {"task_id": task_id})
        harness.execution_tick(task_id)
        self.assertEqual(harness.get_task(task_id)["execution"]["agent_id"], aid)
        self.assertEqual(len(list(harness.execution_records("Demo"))), 1)
        self.assertEqual(self.snapshot(task_id)["task"]["route_reason"], "Manual choice")
        public = harness.invoke_capability("task.status", {"task_id": task_id})
        self.assertNotIn("web", public["execution"]["plan"])

    def test_baseline_returns_eligible_hashes_and_stale_approval_is_rejected(self):
        baseline = self.client.get("/api/v1/projects/Demo/baseline").json()
        order = self.fixture.order()
        self.assertEqual(baseline["source_sha256"], order["source_sha256"])
        self.assertEqual(baseline["files"], order["write_paths"])
        task_id = self.task_created()
        self.start(task_id)
        response = self.command(task_id, "approve", reviewed_sha256="a" * 64, review_notes="checked")
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("snapshot", response.json())
        self.assertEqual((self.fixture.project / "app.py").read_text(), "value = 1\n")
        self.publisher.pending.join()
        rows = self.journal.read_after(0, task_id=task_id)
        self.assertTrue(any(row["type"] == "command.rejected" and row["actor"] == "web" for row in rows))

    def test_web_approval_audits_operator_and_does_not_count_as_model_approval(self):
        task_id = self.task_created()
        self.start(task_id)
        sha = self.snapshot(task_id)["candidate"]["sha256"]
        with patch.object(self.fixture.controller, "record_native_approval") as maintenance:
            response = self.command(task_id, "approve", reviewed_sha256=sha, review_notes="checked exact candidate")
        self.assertEqual(response.status_code, 200, response.text)
        maintenance.assert_not_called()
        audits = [json.loads(line) for line in (self.state / "audit.jsonl").read_text().splitlines()]
        self.assertTrue(any(row["action"] == "codex_review_authorized" and row["actor"] == "operator:web"
                            and row["candidate_sha256"] == sha for row in audits))

    def test_resume_reuses_session_and_invalidates_review_candidate(self):
        task_id = self.task_created()
        aid = self.start(task_id)
        sid = harness.agent_status(aid)["session_id"]
        response = self.command(task_id, "resume", instruction="Check edge cases again")
        self.assertEqual(response.status_code, 200, response.text)
        self.fixture.join()
        self.assertEqual(harness.agent_status(aid)["session_id"], sid)
        self.publisher.pending.join()
        rows = self.journal.read_after(0, task_id=task_id)
        self.assertTrue(any(row["type"] == "approval.invalidated" and row["actor"] == "web" for row in rows))

    def test_running_cancellation_preserves_existing_recovery(self):
        task_id = self.task_created()
        entered = threading.Event()

        def wait_for_cancel(_record, _work, _session, _prompt, _budget, cancelled):
            entered.set()
            limit = time.monotonic() + 5
            while time.monotonic() < limit and not cancelled():
                time.sleep(.02)
            return {"status": "cancelled"}

        with patch.object(self.fixture.controller, "native_turn", side_effect=wait_for_cancel):
            harness.execution_tick(task_id)
            self.assertTrue(entered.wait(2))
            response = self.command(task_id, "cancel")
            self.assertEqual(response.status_code, 200, response.text)
            self.fixture.join()
        harness.execution_tick(task_id)
        task = harness.get_task(task_id)
        agent = harness.agent_status(task["execution"]["agent_id"])
        self.assertEqual(task["execution"]["state"], "CANCELLED")
        self.assertEqual(agent["cleanup"]["state"], "retained")

    def test_concurrent_mcp_approval_and_web_cancel_have_one_winner(self):
        task_id = self.task_created()
        aid = self.start(task_id)
        snap = self.snapshot(task_id)
        sync = threading.Barrier(2)

        def approve():
            sync.wait()
            try:
                harness.invoke_capability("codex.approve", {
                    "agent_id": aid, "reviewed_sha256": snap["candidate"]["sha256"], "review_notes": "exact candidate",
                })
            except ValueError:
                return False
            return True

        def cancel():
            sync.wait()
            response = self.command(task_id, "cancel", snap["state_version"])
            self.assertIn(response.status_code, (200, 409), response.text)
            return response.status_code == 200

        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(approve), pool.submit(cancel)]
            self.assertEqual(sum(future.result() for future in results), 1)
        harness.execution_tick(task_id)
        state = harness.get_task(task_id)["execution"]["state"]
        expected = "SUCCEEDED" if results[0].result() else "CANCELLED"
        self.assertEqual(state, expected)

    def test_workflow_snapshot_and_retry_work_before_worker_dispatch(self):
        response = self.create({
            "project": "Demo", "goal": "Explicit workflow", "runner": "workflow",
            "harness": "workflow", "route_reason": "Run the declared DAG",
            "workflow": [{"id": "verify", "commands": [["python3", "-c", "print('verify')"]]}],
            "acceptance_steps": ["verify"],
        })
        self.assertEqual(response.status_code, 202, response.text)
        task_id = response.json()["task_id"]
        first = self.snapshot(task_id)
        self.assertEqual(first["task"]["state"], "CREATED")
        self.assertEqual(first["acceptance"]["items"][0]["state"], "queued")
        with harness.LOCK:
            task = harness.get_task(task_id)
            harness.execution_transition(task, "PLANNING")
            harness.execution_transition(task, "ESCALATED", "Fixture terminal first attempt")
        retry = self.command(task_id, "retry")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["task"]["state"], "CREATED")
        self.assertEqual(harness.get_task(task_id)["execution"]["attempt"], 2)

    def test_forbidden_approval_command_is_not_dispatched(self):
        task_id = self.task_created()
        for command in ("host.operation.approve", "git.remote.push", "deployment.request", "model.promote", "device.ios.install.start"):
            self.assertEqual(self.command(task_id, command).status_code, 400)
