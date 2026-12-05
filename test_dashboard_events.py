import concurrent.futures
import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard_events as events
import server as harness
import test_codex_controller


class EventJournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.journal = events.EventJournal(self.state)

    def append(self, task="task-a", payload=None):
        return self.journal.append(task, "Demo", "task.state_changed", "system", payload=payload)

    def test_reopen_preserves_rows_and_increasing_sequence(self):
        self.assertEqual(self.journal.last_seq(), 0)
        self.assertEqual(self.append(), 1)
        self.journal = events.EventJournal(self.state)
        self.assertEqual(self.append(), 2)
        self.assertEqual(self.journal.last_seq(), 2)
        self.assertEqual(self.journal.min_seq(), 1)
        self.assertEqual(self.journal.path.stat().st_mode & 0o777, 0o600)
        with self.journal._connect() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_filter_limit_and_cursor(self):
        self.append()
        self.append("task-b")
        self.append(payload={"from": "QUEUED", "to": "RUNNING"})
        self.append()
        page = self.journal.read_after(1, task_id="task-a", limit=1)
        self.assertEqual([r["seq"] for r in page], [3])
        self.assertEqual(page[0]["payload"], {"from": "QUEUED", "to": "RUNNING"})

    def test_payload_limit_uses_utf8_bytes(self):
        self.append(payload="x" * 8190)
        with self.assertRaises(ValueError):
            self.append(payload="한" * 3000)
        self.assertEqual(self.journal.last_seq(), 1)

    def test_concurrent_writers(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=100) as executor:
            rows = list(executor.map(lambda _: self.append(), range(100)))
        self.assertEqual(sorted(rows), list(range(1, 101)))
        self.assertEqual(len(self.journal.read_after(0)), 100)

    def test_retention_preserves_sequence(self):
        with patch.object(events, "MAX_ROWS", 3):
            first = self.append()
            with self.journal._connect() as db:
                db.execute("UPDATE events SET ts='2020-01-01T00:00:00+00:00' WHERE seq=?", (first,))
            self.assertEqual(self.append(), 2)
            self.assertEqual(self.journal.min_seq(), 2)
            for _ in range(3):
                self.append()
            self.assertEqual([r["seq"] for r in self.journal.read_after(0)], [3, 4, 5])
        self.assertEqual(events.EventJournal(self.state).last_seq(), 5)

    def test_full_subscriber_is_disconnected(self):
        with patch.object(events, "QUEUE_LIMIT", 2):
            slow = self.journal.subscribe(task_id="task-a")
            fast = self.journal.subscribe()
        for _ in range(3):
            seq = self.append()
            self.assertEqual(fast.get_nowait(), seq)
        self.assertIsNone(slow.get_nowait())
        self.assertNotIn(slow, self.journal.subscribers)
        self.assertIn(fast, self.journal.subscribers)


class ControllerEventTests(unittest.TestCase):
    def fixture(self):
        fixture = test_codex_controller.ControllerTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        journal = events.EventJournal(fixture.state)
        publisher = events.EventPublisher(journal)
        self.addCleanup(publisher.close)
        swap = patch.object(harness, "DASHBOARD_EVENTS", publisher)
        swap.start()
        self.addCleanup(swap.stop)
        return fixture, journal, publisher

    def run_native_task(self, fixture):
        order = fixture.order()
        execute = events.mcp_tool(harness.execute_task)
        self.assertEqual(inspect.signature(execute), inspect.signature(harness.execute_task))
        task = execute("Demo", order["goal"], "dashboard", "agent", codex_order=order)
        harness.execution_tick(task["id"])
        fixture.join()
        harness.execution_tick(task["id"])
        current = harness.get_task(task["id"])
        self.assertEqual(current["execution"]["state"], "REVIEW_PENDING")
        agent = harness.agent_status(current["execution"]["agent_id"])
        harness.codex_approve(agent["id"], agent["candidate_sha256"], "Fixture review")
        harness.execution_tick(task["id"])
        self.assertEqual(harness.get_task(task["id"])["execution"]["state"], "SUCCEEDED")
        return task

    def test_native_controller_publishes_ordered_notifications(self):
        fixture, journal, publisher = self.fixture()
        task = self.run_native_task(fixture)
        publisher.pending.join()
        rows = journal.read_after(0, task_id=task["id"])
        self.assertEqual(rows[0]["type"], "task.created")
        self.assertEqual(rows[0]["actor"], "chatgpt-mcp")
        types = [row["type"] for row in rows]
        self.assertLess(types.index("acceptance.result"), types.index("candidate.ready"))
        self.assertLess(types.index("candidate.ready"), types.index("approval.granted"))
        transitions = [row["payload"]["to"] for row in rows if row["type"] == "task.state_changed"]
        self.assertEqual(transitions, ["CREATED", "PLANNING", "QUEUED", "REVIEW_PENDING", "VERIFYING", "SUCCEEDED"])

    def test_append_failure_does_not_change_original_flow(self):
        fixture, journal, publisher = self.fixture()
        with patch.object(journal, "append", side_effect=OSError("fixture write failure")):
            with self.assertLogs(events.LOG, level="WARNING"):
                self.run_native_task(fixture)
                publisher.pending.join()
        self.assertEqual(journal.last_seq(), 0)


    def test_alternative_provider_event_nodes_match_snapshot(self):
        import json
        fixture, journal, publisher = self.fixture()
        order = fixture.order()
        with patch.dict(harness.CONFIG, {"execution_providers": {"ollama": {"enabled": True}}}), patch.object(
                harness, "model_api", return_value={"done": True, "response": json.dumps({"changes": [{
                    "path": "app.py", "before": order["write_paths"]["app.py"], "text": "value = 2\n"}]})}):
            task = harness._execute_task("Demo", order["goal"], "alternative-event", "agent",
                codex_order=order, web={"harness": "ollama", "planner": "gpt"})
            harness.execution_tick(task["id"])
            fixture.join()
            harness.execution_tick(task["id"])
        snapshot = __import__("dashboard_graph").Snapshots(harness, journal).build_snapshot(task["id"])
        self.assertEqual([n["id"] for n in snapshot["nodes"] if n["kind"] == "agent"], ["agent:ollama"])
        self.assertEqual(snapshot["task"]["state"], "REVIEW_PENDING")
        publisher.pending.join()
        rows = journal.read_after(0, task_id=task["id"])
        self.assertEqual(rows[0]["payload"]["harness"], "ollama")
        self.assertTrue(any(row["type"] == "candidate.ready" for row in rows))
        self.assertTrue(any(row["type"] == "node.state_changed" and row["node"] == "agent:ollama" for row in rows))
