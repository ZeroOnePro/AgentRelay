"""Route authenticated dashboard commands to existing controllers."""

import hashlib
import json

from dashboard_events import ACTOR

ORDER_FIELDS = frozenset((
    "goal", "revision", "source_sha256", "write_paths", "steps", "interfaces", "prohibited",
    "edge_cases", "acceptance", "required_outputs", "escalation", "evidence",
))
COMMAND_FIELDS = {
    "cancel": set(), "approve": {"reviewed_sha256", "review_notes"},
    "resume": {"instruction"}, "retry": set(),
}


class CommandError(ValueError):
    def __init__(self, status, message, *, snapshot=None):
        super().__init__(message)
        self.status = status
        self.snapshot = snapshot


class Commands:
    def __init__(self, harness, snapshots):
        self.h = harness
        self.snapshots = snapshots

    def baseline(self, project):
        # Preserve the MCP result while reusing its exact eligible source snapshot.
        return self.h.CODEX.baseline(project, include_files=True)

    def create(self, payload, key):
        prev = ACTOR.set("web")
        try:
            return self._create(payload, key)
        finally:
            ACTOR.reset(prev)

    def _create(self, payload, key):
        project = payload.get("project")
        runner = payload.get("runner")
        harness = payload.get("harness")
        reason = payload.get("route_reason")
        if not isinstance(project, str) or not isinstance(payload.get("goal"), str):
            raise CommandError(422, "A project and goal are required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise CommandError(422, "A routing reason is required")
        common = {"project", "runner", "harness", "route_reason", "timeout_seconds", "max_steps"}
        if runner == "agent" and harness == "codex_oss":
            if not ORDER_FIELDS <= payload.keys() or payload.keys() - (ORDER_FIELDS | common):
                raise CommandError(422, "Invalid Work Order fields")
            order = {field: payload[field] for field in ORDER_FIELDS}
            paths = order["write_paths"]
            if not isinstance(paths, list):
                raise CommandError(422, "write_paths requires a list")
            mapped = {}
            for path in paths:
                if not isinstance(path, dict) or set(path) != {"path", "sha256"} or not isinstance(path["path"], str):
                    raise CommandError(422, "Invalid write path or SHA-256")
                if path["path"] in mapped:
                    raise CommandError(422, "Duplicate write path")
                mapped[path["path"]] = path["sha256"]
            order["write_paths"] = mapped
            args = {"codex_order": order}
        elif runner == "workflow" and harness == "workflow":
            if payload.keys() - (common | {"goal", "workflow", "acceptance_steps", "outputs"}):
                raise CommandError(422, "Workflow requires an explicit DAG and acceptance step IDs")
            args = {"workflow": payload.get("workflow"), "acceptance_steps": payload.get("acceptance_steps"),
                    "outputs": payload.get("outputs")}
        else:
            raise CommandError(422, "Unregistered runner or harness")
        meta = {"origin": "web", "route_reason": reason.strip(), "harness": harness,
                "request_hash": hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()).hexdigest()}
        try:
            record = self.h._execute_task(project, payload["goal"], key, runner,
                                          timeout_seconds=payload.get("timeout_seconds", 900),
                                          max_steps=payload.get("max_steps", 24), web=meta, **args)
        except self.h.TaskIdempotencyConflict as exc:
            raise CommandError(409, str(exc)) from exc
        except (TypeError, KeyError, AttributeError) as exc:
            raise CommandError(422, "Invalid Work Order fields") from exc
        except ValueError as exc:
            raise CommandError(422, str(exc)) from exc
        self.h.dashboard_publish(record, "command.accepted", None, {"command": "create"})
        return {"task_id": record["id"]}

    def run(self, task_id, payload):
        prev = ACTOR.set("web")
        try:
            with self.h.LOCK:
                task, child = self.snapshots.related(task_id)
                try:
                    result = self._run(task, child, payload)
                except CommandError as exc:
                    command = payload.get("type")
                    self.h.dashboard_publish(task, "command.rejected", None, {
                        "command": command if isinstance(command, str) and command in COMMAND_FIELDS else "unknown",
                        "reason": str(exc)[:500],
                    })
                    raise
                self.h.dashboard_publish(task, "command.accepted", None, {"command": payload["type"]})
                return result
        finally:
            ACTOR.reset(prev)

    def _run(self, task, child, payload):
        command = payload.get("type")
        if not isinstance(command, str) or command not in COMMAND_FIELDS:
            raise CommandError(400, "Unknown dashboard command")
        if payload.keys() != COMMAND_FIELDS[command] | {"type", "expected_state_version"}:
            raise CommandError(422, "Invalid command fields")
        task_id = task["id"]
        state = self.snapshots.build_snapshot(task_id)
        if payload["expected_state_version"] != state["state_version"]:
            raise CommandError(409, "Task or worker state changed", snapshot=state)
        execution = task.get("execution")
        if not execution:
            raise CommandError(409, "Task has no executable worker", snapshot=state)
        plan = execution["plan"]
        if command == "cancel":
            if (execution["state"] in self.h.EXECUTION_TERMINAL or execution.get("cancel_requested")
                    or child and (child.get("review") or child.get("cancel_requested")
                                  or child.get("status") in {"succeeded", "applying", "cancelled", "failed"})):
                raise CommandError(409, "Task cancellation is no longer available", snapshot=state)
        elif command in ("approve", "resume"):
            if plan["runner"] != "agent" or not child or child.get("backend") != "codex_oss":
                raise CommandError(409, "No eligible native worker", snapshot=state)
        elif command == "retry" and plan["runner"] != "workflow":
            raise CommandError(409, "Native tasks require a corrective instruction", snapshot=state)
        for key in COMMAND_FIELDS[command]:
            if not isinstance(payload.get(key), str):
                raise CommandError(422, "Invalid command input")
        try:
            if command == "cancel":
                self.h.cancel_task_execution(task_id)
            elif command == "approve":
                self.h.CODEX.approve(child["id"], payload["reviewed_sha256"], payload["review_notes"], actor="operator:web")
            elif command == "resume":
                self.h.agent_resume(child["id"], payload["instruction"])
            else:
                self.h.resume_task_execution(task_id)
        except ValueError as exc:
            raise CommandError(409, str(exc), snapshot=self.snapshots.build_snapshot(task_id)) from exc
        return self.snapshots.build_snapshot(task_id)
