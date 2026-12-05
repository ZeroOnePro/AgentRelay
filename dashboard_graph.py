"""Build dashboard snapshots from existing Harness records."""

import hashlib
import json

STATE = {
    "CREATED": "queued", "PLANNING": "queued", "QUEUED": "queued",
    "RUNNING": "running", "VERIFYING": "running", "REVIEW_PENDING": "review_pending",
    "CORRECTION_PENDING": "correction_pending", "BLOCKED": "failed",
    "ESCALATED": "failed", "SUCCEEDED": "succeeded", "FAILED": "failed",
    "CANCELLED": "cancelled", "INTERRUPTED": "interrupted",
    "pending": "queued", "queued": "queued", "submitting": "running",
    "submitted": "running", "running": "running", "applying": "running",
    "review_pending": "review_pending", "passed": "succeeded", "succeeded": "succeeded",
    "blocked": "failed", "failed": "failed", "timeout": "failed", "log_limit": "failed",
    "interrupted": "interrupted", "cancelled": "cancelled", "missing": "interrupted",
    "retained": "queued", "cleanup_pending": "queued", "cleaned": "succeeded",
}


def map_state(status):
    return STATE[status]


def node(id, kind, state, rank, *, model=None, jobs=(), record=None, provider=None, provider_name=None):
    record = record or {}
    titles = {
        "origin": "요청", "work_order": "작업 지시", "router": "실행기 선택",
        "agent": "Codex", "scope_check": "범위 확인", "acceptance": "검증",
        "review": "검토", "apply": "반영", "cleanup": "정리",
    }
    return {
        "id": id, "kind": kind, "title": provider_name if kind == "agent" and provider_name else titles.get(kind, id),
        "state": state, "rank": rank, "lane": 0, "harness": (provider or "codex_oss") if kind == "agent" else None,
        "model": model, "started_at": record.get("started_at", record.get("created_at")),
        "ended_at": record.get("finished_at"), "job_ids": list(jobs),
    }


def edge(src, dst, kind="flow"):
    return {"from": src, "to": dst, "kind": kind}


class Snapshots:
    def __init__(self, harness, journal):
        self.h = harness
        self.journal = journal

    def agents(self, project=None):
        projects = self.h.list_projects() if project is None else [project]
        rows = []
        for adapter in self.h.CODEX.adapters.values():
            readiness = {name: self.h.CODEX.provider_readiness(name, adapter.id) for name in projects}
            rows.append({"id": adapter.id, "name": adapter.name,
                         "registered": adapter.id == "codex_oss" or any(r.get("ready") for r in readiness.values()),
                         "capabilities": sorted(adapter.capabilities), "readiness": readiness})
        return rows

    def tasks(self, project, limit, before, *, unfinished=False, include_steps=False):
        if project is not None:
            self.h.project_root(project)
        records = self.h.task_records(project)
        ordered = sorted((self.summary(t, include_steps=include_steps) for t in records), key=lambda t: (t["updated_at"], t["id"]), reverse=True)
        if unfinished:
            ordered = [task for task in ordered if map_state(task["state"]) not in {"succeeded", "cancelled"}]
        total = len(ordered)
        if before:
            pos = next((i for i, item in enumerate(ordered) if item["id"] == before), None)
            if pos is None:
                raise ValueError("Unknown cursor")
            ordered = ordered[pos + 1:]
        return {"tasks": ordered[:limit], "before": ordered[limit - 1]["id"] if len(ordered) > limit else None,
                "total": total}

    def project_jobs(self, project):
        with self.h.LOCK:
            active = [job["status"] for job in self.h.JOBS.values()
                      if job["project"] == project and job["status"] in {"running", "queued"}]
        return {"running": active.count("running"), "queued": active.count("queued")}

    def summary(self, task, child=None, *, include_steps=False):
        e = task.get("execution", {})
        plan = e.get("plan", {})
        runner = plan.get("runner")
        web = plan.get("web", {})
        state = e.get("state")
        if state is None:
            statuses = {step["status"] for step in task["steps"]}
            state = next((key for key in ("failed", "blocked", "running") if key in statuses),
                         "passed" if statuses == {"passed"} else "pending")
        map_state(state)
        return {
            "id": task["id"], "project": task["project"], "goal": task["goal"], "state": state, "runner": runner,
            **({"remaining_steps": [{"text": step["description"], "state": step["status"]}
                                    for step in task["steps"] if step["status"] != "passed"]}
               if include_steps else {}),
            "harness": (child or {}).get("backend", web.get("harness", "codex_oss" if runner == "agent" else None)),
            "model": (child or {}).get("model_pin", {}).get("model"),
            "planner": web.get("planner"), "execution_reason": e.get("reason"),
            "route_reason": web.get("route_reason"), "origin": web.get("origin"), "created_at": task["created_at"],
            "updated_at": task.get("updated_at", task["created_at"]),
        }

    def related(self, task_id):
        task = self.h.get_task(task_id)
        e = task.get("execution", {})
        child = self.h.execution_child(task) if e.get("agent_id") or e.get("workflow_id") else None
        return task, child

    def authorized_log(self, task_id, job_id, offset, limit):
        with self.h.LOCK:
            task, child = self.related(task_id)
            ids = set(task.get("execution", {}).get("job_ids", ()))
            for step in task["steps"]:
                ids.update(step["job_ids"])
            if child:
                ids.update(self.h.execution_job_ids(child, task["execution"]["plan"]["runner"]))
            if job_id not in ids or self.h.get_job_status(job_id)["project"] != task["project"]:
                raise ValueError("Unknown task log")
        return self.h.get_job_logs(job_id, offset, limit)

    def candidate_file(self, task_id, path):
        with self.h.LOCK:
            task, child = self.related(task_id)
            if not child or not self.h.CODEX.supports(child.get("backend")):
                raise ValueError("No available candidate")
            file = self.h.codex_candidate_file(child["id"], path)
            expected = child["changes"][path]["before"]
            if expected == "NEW":
                return file | {"before_text": ""}
            try:
                source = self.h.read_file(task["project"], path)
            except (OSError, ValueError):
                source = {}
            return file | {"before_text": source["text"] if source.get("sha256") == expected else None}

    def build_snapshot(self, task_id):
        last_seq = self.journal.last_seq()
        with self.h.LOCK:
            task, child = self.related(task_id)
        e = task.get("execution", {})
        plan = e.get("plan", {})
        child = child or {}
        summary = self.summary(task, child)
        status = summary["state"]
        ui_state = "waiting_user" if status == "BLOCKED" and e.get("wait_for_user") else map_state(status)
        runner, model = summary["runner"], summary["model"]
        workflow_steps = child.get("steps")
        if runner == "workflow" and workflow_steps is None:
            workflow_steps = self.h.workflow_plan(task["project"], plan["workflow"])
        items = self.acceptance_items(task, child, plan, workflow_steps)
        check = {"items": items, "total": len(items), "passed": sum(item["state"] == "succeeded" for item in items)}
        nodes = [node("origin", "origin", "succeeded", 0), node("work_order", "work_order", "succeeded", 1)]
        if summary["planner"] == "gpt":
            nodes[1].update(title="GPT 작업 지시", harness="GPT")
        edges = [edge("origin", "work_order")]
        candidate = None
        if runner == "agent":
            candidate, extra, links = self.native_nodes(summary, child, ui_state, check)
            nodes += extra
            edges += links
        elif runner == "workflow":
            steps, links = self.workflow_nodes(workflow_steps)
            nodes += steps
            edges += links
        else:
            nodes += [node("acceptance", "acceptance", ui_state, 2)]
            edges += [edge("work_order", "acceptance")]
        return {
            "task": summary, "state_version": state_version(task, child), "last_seq": last_seq,
            "last_state_seq": self.journal.last_state_seq(task_id, last_seq),
            "acceptance": check, "candidate": candidate, "local_approvals": [], "nodes": nodes, "edges": edges,
        }

    def acceptance_items(self, task, child, plan, workflow_steps):
        if plan.get("runner") == "agent":
            by_index = child.get("test_evidence", ())
            result = []
            for i, argv in enumerate(plan["acceptance"]):
                item = by_index[i] if i < len(by_index) else {}
                result.append({"index": i + 1, "argv": argv, "state": map_state(item.get("status", "pending")),
                               "job_id": item.get("job_id"), "exit_code": item.get("exit_code")})
            return result
        if plan.get("runner") == "workflow":
            by_id = {step["id"]: step for step in workflow_steps}
            return [
                {"index": i, "argv": step["commands"], "state": map_state(step["status"]),
                 "job_id": step.get("job_id"), "exit_code": step.get("exit_code")}
                for i, step in enumerate((by_id[gate] for gate in plan["gates"]), 1)
            ]
        return [{"index": i, "argv": None, "state": map_state(step["status"]),
                 "job_id": (step["job_ids"] or [None])[-1], "exit_code": None}
                for i, step in enumerate(task["steps"], 1)]

    def native_nodes(self, summary, child, ui_state, check):
        has_candidate = child.get("candidate_sha256") and child.get("status") == "review_pending"
        candidate = None
        if has_candidate:
            candidate = {"sha256": child["candidate_sha256"],
                         "changed_files": [{"path": path, "sha256": change["after"]}
                                           for path, change in sorted(child["changes"].items())]}
        worker = map_state(child["status"]) if child else ("cancelled" if ui_state == "cancelled" else "queued")
        if ui_state in ("waiting_user", "correction_pending"):
            worker = ui_state
        accept = "succeeded" if check["total"] and check["passed"] == check["total"] else (
            "failed" if child.get("acceptance_job") else ("running" if child.get("candidate_sha256") and child.get("status") == "running" else "queued"))
        reviewed = bool(child.get("review"))
        provider = summary.get("harness") or "codex_oss"
        provider_name = self.h.CODEX.adapter(provider).name if self.h.CODEX.supports(provider) else provider
        agent_node = "agent:" + provider
        states = [
            ("router", "router", "succeeded"), (agent_node, "agent", worker),
            ("scope_check", "scope_check", "succeeded" if child.get("candidate_sha256") else "queued"),
            ("acceptance", "acceptance", accept),
            ("review", "review", "succeeded" if reviewed else ("review_pending" if has_candidate else "queued")),
            ("apply", "apply", worker if reviewed else "queued"),
            ("cleanup", "cleanup", map_state((child.get("cleanup") or {}).get("state", "pending"))),
        ]
        nodes = [node(id, kind, state, rank, model=summary["model"] if kind == "agent" else None,
                      jobs=child.get("jobs", ()) if kind in ("agent", "acceptance") else (),
                      record=child if kind == "agent" else None, provider=provider, provider_name=provider_name)
                 for rank, (id, kind, state) in enumerate(states, 2)]
        ids = ["work_order", *(n["id"] for n in nodes)]
        return candidate, nodes, [edge(a, b) for a, b in zip(ids, ids[1:])] + [edge("review", agent_node, "correction")]

    def workflow_nodes(self, steps):
        remaining = {step["id"]: step for step in steps}
        ranks, nodes, edges = {}, [], []
        while remaining:
            ready = [s for s in remaining.values() if all(dep in ranks for dep in s["depends_on"])]
            if not ready:
                raise ValueError("Invalid persisted workflow")
            for step in ready:
                key = step["id"]
                parents = step["depends_on"]
                rank = max((ranks[dep] + 1 for dep in parents), default=2)
                ranks[key] = rank
                new_node = node(key, "workflow_step", map_state(step["status"]), rank, record=step,
                                jobs=[step["job_id"]] if step.get("job_id") else [])
                new_node["lane"] = sum(n["rank"] == rank for n in nodes)
                nodes.append(new_node)
                edges.extend(edge(dep, key) for dep in parents or ["work_order"])
                del remaining[key]
        return nodes, edges

def state_version(task, child):
    """Independent of notification delivery and checked under the Harness lock."""
    execution = task.get("execution", {})
    worker_fields = ("id", "status", "cancel_requested", "candidate_sha256",
                     "resume_count", "retry_of", "review", "session_id")
    version = [task["id"], task["revision"], execution.get("attempt"), execution.get("state"),
               execution.get("cancel_requested"), {field: child.get(field) for field in worker_fields}]
    encoded = json.dumps(version, sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()
