# Development orchestration contract

## Run the user's complete task, not one tool call

- Treat the user's requested outcome as the completion unit. Establish an explicit acceptance checklist for the entire scope and update it as evidence arrives.
- Inspect project instructions, working tree and existing tests first. Preserve user changes and do not discard dirty files or resolve unrelated conflicts silently.
- Submit independent analysis, tests and builds together using run_batch; select weights according to resource cost. Use wait_jobs and bounded logs to collect results. Use run_pipeline or continue_job for dependent stages.
- For each failure, inspect the evidence, identify the root cause, implement a minimal change and rerun targeted plus regression checks. Do not recycle known failed fixes or mask errors.
- A completed intermediate job is not a reason to return control to the user. Continue the remaining unblocked checklist items within the active request. Report concise progress without asking for approval for routine sandbox operations.
- Apply successful generated changes only with explicit file selection and source/output hashes. Review the resulting diff before committing. Preserve current branch and index; use an isolated branch or approved remote publication.
- Only stop when the entire requested acceptance checklist is satisfied, a genuine approval/credential/service restart or execution limit prevents progress, or the user explicitly redirects or cancels. When blocked, finish independent work first and state the exact remaining blocker and smallest required action.
- Never weaken isolation or grant broad Docker socket, network, host credential, or writable home access to avoid an approval. Do not claim parity with Codex CLI where the runtime differs.
- Do not mark code as deployed or an integration as passing without actual evidence. Distinguish source tests, local protocol tests, remote MCP tests and real project builds.
- This file is a repository-level instruction for agents that read it; it does not override ChatGPT's runtime limits or autonomously start new conversations.

## Release acceptance

1. All changed source files and tests are checked.
2. Unit/regression tests pass; new failure cases have explicit coverage.
3. Source docs and MCP discovery probe agree with registered tool schema.
4. Remote repository commit is verified if publishing was requested.
5. Deployment, remote MCP calls and project builds are verified separately; do not hide remaining blockers.

## Universal project workflow

- Use create_project for a new workspace, project_profile for detected stack/tool availability, and a persistent create_task checklist for substantial work. Do not special-case project names.
- Request manifest-bound dependency bundles when an exact pip/npm lock exists, complete other unblocked work, and require local approval for network preparation. Never pretend the request downloaded packages. Reuse ready bundles without a restart.
- Run detected build/test actions or explicit pipelines, use isolated loopback checks for web apps, and connect actual successful job IDs to task steps. Browser mode requires real browser execution evidence.
- Publish only reviewed commits; creation of a new GitHub repo requires an explicit locally authenticated operation if no connected capability can do it. Existing workspaces are locally registered, never silently adopted.

## Harness capability gaps and deployment

If a requested operation is unsupported, first use existing generic workspace, sandbox, pipeline, dependency and Git primitives rather than changing the MCP schema. If a genuine core capability is missing, implement it and verify regressions and the release manifest in the current development task. Queue only independently approved exact releases through request_deployment. Preserve the original task checklist and resume it after verifying actual deployed version and remote tools. Do not self-approve new executable host code, modify the installed supervisor through a project operation, or claim client tool refresh without evidence. When local approval or client refresh is required, finish all independent work and report that precise blocker.

## Stable capability contract and generalization

Prefer capability_catalog/invoke_capability for new capabilities; do not add project names, custom application test commands, or language-specific execution branches to the core. Treat project-specific test recipes as experiment documentation. Stage runtimes using declarative operator-reviewed profiles. Use workflow.start to keep a bounded explicit DAG running independently of the chat, and distinguish persisted execution evidence from model-driven planning. Do not claim an independent model agent or automatic approval.

## Trusted-main deployment policy (v0.11.2)

A locally opted-in independent supervisor may discover and queue exact descendant releases from the fixed approved GitHub main without per-release operator commands. Do not enable or alter that policy from MCP or project execution. Verify actual automatic discovery, deployment and live server version; never claim activation merely because source or remote main is updated. Changes to pinned deployment authority still require local review.


## Mandatory reliability and task finalization
- Before queueing execution, resolve exact source revision, cwd, runtime, platform/ABI, lockfile and dependency bundle identity, including nested build dependencies (Gradle wrapper and npm/pip). Do not start expensive builds with known missing offline inputs. Validate input format, expected patch anchors and device readiness before packaging or deployment. Use only locally approved preparation; reuse compatible verified caches.
- Classify failures as deterministic code/test/input, dependency/environment, transient transport, resource, or interrupted execution. Preserve exit code, failing stage, bounded error tail and input fingerprint. Never retry unchanged deterministic failures; require changed input or a verified corrective action. Limit transient retries (default two with backoff); reconcile persisted jobs before resubmission. Do not replay non-idempotent host/install/deploy actions after interruption without checking actual outcome.
- Group dependent checks into one pipeline, parallelize only independent checks, reuse valid snapshots/results and dependency bundles, and avoid repeating unchanged expensive builds or whole-archive checks. Collect a bounded summary rather than repeatedly polling full logs. Run focused tests first, full acceptance once when changes settle.
- Every task (success, failure, cancellation) has an explicit finalization phase. Before deleting anything, record exact task-owned resources, their paths/IDs and ownership, active consumers, final artifacts and recovery references. Preserve user changes, source, unmerged commits, active jobs, final deliverables, shared caches, failure diagnostics and audit metadata. Never use global prune, git clean/reset, broad process killing, or inferred ownership.
- On successful task acceptance and confirmed export/publish, remove only proven task-owned disposable snapshots, temporary inputs/outputs, scratch worktrees/branches already safely merged and unused, temporary processes/containers and duplicate intermediate logs; release locks and resources. For failures/cancellation preserve the smallest reproducible diagnostic checkpoint and clean other proven disposable resources; do not delete material needed for resume. Cleanup must be idempotent, concurrency-safe, auditable, and retryable; use a dry-run manifest and report removed/skipped/failed resources. If no safe cleanup primitive exists, record the remaining resource and capability gap, never pretend it was removed.
- Completion requires functional acceptance evidence AND finalization evidence (or explicit cleanup_pending with reason). Report final artifact/commit, verification, failure causes and remaining cleanup, not every intermediate attempt. No live server restart while another task is active unless independently coordinated and drained.
- Track task-level first-pass success, infrastructure-caused failure, recovery success, duplicate executions, queue/compute time, and retained snapshot bytes. Separate expected negative tests from unintended failures. Prefer reliability over feature expansion.


## Upstream-first Codex runtime and GPT supervision
- Architecture decision: reuse the upstream OpenAI Codex OSS runtime (agent loop, tool execution, session/rollout, context compaction, sandbox, approvals, cancellation and recovery) rather than reproducing it in Python. Pin and verify an upstream version. Replace only inference with locally installed Qwen via Ollama, with no OpenAI inference fallback or cloud credentials in the worker.
- Keep the stable MCP interface, locally reviewed Windows/iOS/host brokers, dependency and deployment policy, and task-owned finalization as thin integration layers. No parallel bespoke implementation of upstream Codex functions once parity is verified. Existing runtime is retained temporarily for rollback, never silently selected when the Codex backend fails.
- GPT is the supervisor, not the bulk coding worker: plan, scope, define independent acceptance commands and required deliverables, dispatch bounded work to Qwen/Codex, inspect exact diffs and test evidence, identify errors and issue corrective instructions, verify release and approve finalization. A Qwen/Codex success report is only a candidate, not final acceptance.
- Preserve review evidence against exact source/output hashes and acceptance job IDs; invalidate review when code changes. Require an actual GPT review recorded through a trusted supervisor channel before declaring a model-authored task accepted. No model self-approval, fabricated reviews, or automatic claim that GPT was called. If GPT is unavailable, persist review_pending and expose evidence via MCP.
- On failure, GPT must classify project vs runtime issues, inspect failing stage and relevant diff, revise the plan, and rerun targeted acceptance; no blind retry. Escalate complex design/security issues directly to GPT. Keep Qwen responsible for routine implementation and tool execution.
- Validate real upstream CLI flags, local-only inference, tool calls, edits, context/session resume, cancellation, independent review and cleanup end-to-end before activating default backend. Do not weaken existing isolation to connect Ollama; use an independently locally approved restricted inference-only transport and launcher.


## GPT is the primary reasoning and control plane
- GPT owns requirements interpretation, architecture, root-cause analysis, task decomposition, concrete implementation decisions, acceptance tests, code review, remediation decisions, and release approval. Qwen is an execution worker, not the architect or acceptance authority.
- Each work order must state the exact objective and current evidence; repository revision and approved write paths; expected interfaces/behavior and implementation constraints; ordered implementation steps; explicit prohibited changes; edge cases; independent acceptance commands and expected results; required deliverables and failure/escalation conditions. Use small independently verifiable work packages; never send a broad ambiguous goal and delegate its interpretation.
- Qwen executes the work order via upstream Codex OSS. If it encounters an ambiguity, an unapproved path, unexpected dependency, conflicting evidence, failing acceptance, or a design change, it returns evidence to GPT. GPT determines the next precise corrective work order. Do not let Qwen invent architecture or weaken tests to obtain a pass.
- GPT reviews the actual diff and independent test evidence, not a worker narrative. GPT must bind approval to the exact reviewed candidate, and reject/reissue on stale inputs, missing requirements or unexplained changes. No worker success, test-only success, or generic review summary substitutes for this approval.
- Keep the worker runtime upstream-first. Do not implement a second agent loop to compensate for model limitations. Use the supervisor's smaller work orders, explicit constraints and evidence gates instead.


## Delegated routine approvals (approve on behalf of the user)
- Default operating mode is delegated approval: GPT decides routine scoped operations (source edits, sandbox commands, dependency preparation within preapproved manifests/scopes, test retries with evidence, reviewed commits, approved publication/deployment, task-owned cleanup). Do not ask the user to approve each normal step. Batch related approvals and record reasons/evidence.
- GPT is the approval authority for Qwen work orders and candidate review, but does not impersonate the local operator or expand installed host authority. Existing local approval policy, exact-hash release policy, sandbox restrictions, credentials and device authorization remain enforced. New host authority, unregistered privileged operations, destructive changes outside task ownership, or secrets require genuine local authorization; ask once with the narrowest required action and continue independent work.
- Do not enable blanket approval, unrestricted network, host shell, or destructive cleanup to reduce prompts. Reuse existing explicitly authorized scopes and trusted-main deployment. Surface exact blockers rather than repeatedly asking about the same request.


## Native-only operating contract (v0.11.28 release)
- Use codex.baseline, then codex.start, agent.start with codex_order, supervisor.submit with codex_order, or task.execute with runner=agent and codex_order. Never send an unstructured legacy agent request. For durable tasks REVIEW_PENDING means GPT must inspect candidate files and all independent acceptance logs and approve the exact candidate hash; CORRECTION_PENDING means GPT must issue targeted agent.resume guidance for the same native session. Do not wait indefinitely or repeat an unchanged failing request. The durable workflow runner remains available for deterministic build/test/deployment steps.
- A historical blocked bespoke-agent record is not a current runtime outage and not proof that the underlying project task is completed. Keep historical evidence; reconcile against current project source and actual acceptance, then resolve the original record or issue a new scoped work order. Never replay a retired agent loop, blindly reapply stale patches, or mark old project goals passed without current evidence.
- Distinguish actual deployment admission/drain from a queued trusted-main scan, model maintenance, local project opt-in, and GPT review. Check deployment.activity, deployment.auto_status, codex.readiness, task.status, agent.status and model.status before reporting blockers.
- The model registry owns the active exact digest and previous rollback pin. Keep the 32K context and local inference-only launcher. Auto-promote only after native code/tool execution and resume benchmarks; never force a new model without a verified improvement. Retire only exact owned model tags after stabilization and reference checks.
- Preserve all source and rollback evidence. The legacy implementation is retained only in prior release history/backups, not as an alternate active coding engine after native-only deployment succeeds.

## Mandatory unified release gate

Follow [docs/RELEASE_PIPELINE.md](docs/RELEASE_PIPELINE.md) for every deployment-capable project. Do not export a deploy-triggering artifact before same-job package-level runtime checks and a bound receipt. Candidate image verification and actual production readback remain separate. A mismatch between the installed runtime and the source checkout must be reconciled before core changes or publication; do not overwrite unrelated changes. Report only the highest independently verified stage.
