# AgentRelay engineering contract

- Chat makes development decisions; the Go MCP service executes scoped deterministic operations. Do not introduce model CLI or model API dependencies.
- Inspect existing source, exact Git revision and local changes. Keep modifications minimal and preserve user changes.
- Use chat_workspace, chat_checkpoint, chat_inspect and bounded logs. Use unique request IDs, SHA-guarded writes, project-scoped commands and independent parallel jobs only. Verify actual exit codes and final Git state.
- Preserve the existing authentication, namespace, cgroup, filesystem and offline network boundaries. Source imports, credential access, remote publication and deployment require separate explicit authority. Never silently expand permissions.
- Define acceptance before implementation. Reproduce failure, correct its cause, run focused and regression checks. Distinguish unit, sandbox integration, remote MCP and actual project verification.
- Clean only proven task-owned disposable artifacts after verification; preserve source, unmerged changes, active jobs, shared caches, checkpoints, audit records and recovery evidence.
- Report exact revision, commands, results and blockers. Do not equate a source commit or skipped tests with live deployment.
