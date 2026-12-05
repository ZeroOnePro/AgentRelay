# Host operation broker (v0.11.16)

The existing sandbox remains the default. The new broker starts no host command until a locally reviewed policy exists. MCP supports only operation IDs, project, status/log paging and cancellation. There is no remote registration, approval, arbitrary argv, shell or environment.

## Local opt-in

From the installed harness (not a workspace copy), using its installed venv Python:

    python server.py --host-ops-enable-diagnostics BudgeBook

This registers three fixed metadata-only diagnostics for the project: budgebook.docker-status, budgebook.windows-bitlocker (C: only), and budgebook.windows-maintenance (exact BudgeBook scheduled task). Windows queries depend on WSL interop and the current user's Windows privileges. A failure is reported, not elevated. This is a one-time local approval for the reviewed installed version; its SHA changes on upgrade and requires review again. Existing entries are not silently replaced.

For a locally reviewed maintenance/build procedure, install the approved executable/scripts and dependencies in a private trusted directory outside the remotely editable workspace and state. Write a 0600 local JSON policy outside those paths, with version 1 and operations keyed by stable operation ID. Each entry has project, exact argv array (absolute executable), cwd, pins (absolute canonical file paths to SHA256; includes executable and all script dependencies), timeout (1–1800s), approval ("once" or "each"), output ("status" or "reviewed-text"). The local operator must review all transitive executable code, ensure the recipe cannot consume remotely mutable code/configuration or secrets, and choose status-only unless stdout is explicitly safe to disclose. The broker verifies pins, not arbitrary interpreter/import behavior. Use "each" for mutations and destructive or sensitive operations. Do not register a general shell or credential dumping operation.

    python server.py --host-ops-install-policy /absolute/private/reviewed-policy.json

For an operation requiring per-run approval:

    python server.py --host-ops-approve JOB_ID

The approval CLI is not exposed via MCP. The policy may be replaced by a locally reviewed empty operations object to revoke future submissions/executions. Already running commands require cancellation; revocation does not undo effects. Do not automatically retry interrupted jobs.

## MCP contract

- host.operation.list(project)
- host.operation.submit(project, operation)
- host.operation.status(project, job_id)
- host.operation.logs(project, job_id, offset, limit)
- host.operation.cancel(project, job_id)

The broker runs a single local worker under the harness UID, with bounded output and timeout, no shell expansion, no inherited stdin or credential environment. It uses durable private records and process-group termination for timeout/cancel. Commands that detach descendants or are externally irreversible need additional local safeguards; a restarted worker marks ambiguous running records interrupted and never replays them. Raw stderr is discarded; only explicitly approved successful UTF-8 text output is exposed. Job results stay in the private state directory, not the project workspace. The remote project association and operation ID are checked on each call. This is locally authorized execution, not a security sandbox for the approved recipe itself.

## Verification

Offline tests cover disabled defaults, no remote approval or argv, exact file pins, project scoping, private policy files, durable result, local approval, cancellation, timeout/output limit, and fixed diagnostic response validation. Real Windows, live Docker and production operations are not validated by the isolated test runner.

## Reconnect to a host operation

Use `host.operation.readiness` to check an approved recipe and obtain its fingerprint. Pass that fingerprint and a stable `request_key` to `host.operation.submit`. A repeated key returns the existing receipt for the same recipe. Use `host.operation.history` to recover recent receipts after reconnecting. These calls retain local approval requirements.
