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


## No terminal handoffs for approved project operations

- Before a build, installation, collection, migration or release, identify the complete set of required host operation IDs. Call `host.operation.readiness` for the whole checklist before changing production state. Do not confuse a diagnostic-only registration with authority to run, recover or deploy a service.
- For an enabled operation with `approval=once`, invoke it directly through `host.operation.submit`. Give each logical attempt a stable non-secret `request_key` and the reviewed fingerprint from readiness. Reconnect using that same key and `host.operation.history`; never ask the user to paste output or rerun a command just because a conversation or MCP session ended.
- Inspect terminal status, reviewed logs, and application acceptance evidence. If an authorized operation fails, diagnose it, repair independent sandbox code, run focused and regression checks, then submit a new logical attempt only when the original outcome is known and the current recipe is still authorized. Never replay an uncertain production mutation.
- Use existing automatically authorized dependency preparation and trusted-main deployment where configured. Do not repeatedly ask the operator to execute commands which an existing capability already performs. Never delegate to another model just to avoid inspecting an available result.
- A missing operation, changed executable pin, explicit per-operation approval, administrator boundary, or disconnected host is a real blocker. Do not create a generic elevated shell, self-register executable policies, or use another execution channel to bypass it. Complete independent work and report the precise missing capability once, without repeated terminal handoffs or unverified success claims.
