# Native Codex + local model migration (0.11.28)
 
This candidate uses upstream Codex CLI for the agent loop. GPT authors structured work orders, reviews exact diffs and test evidence, and approves guarded writes. Qwen is the local inference model, not the final approval authority. No cloud fallback is configured.

## Local activation gate

The existing deployment supervisor pins its own executable, installer and upgrade scripts. This migration changes those files and the release manifest. Do not merge into trusted main until the local deployment authority has been re-reviewed and re-pinned using its supported operator workflow.

Install an operator-reviewed native Linux Codex binary (not the npm shell wrapper), bubblewrap, curl and socat. Copy the reviewed codex_launcher.py to a private local path outside both the project and server state roots, chmod 700, and create its companion codex_launcher.json (chmod 600) with the exact absolute binary path, SHA256, and installed Qwen model:
 
    {"codex":"/absolute/native/codex","codex_sha256":"<verified binary digest>","model":"<installed 32K alias>","context_window":32768,"allow_model_rotation":true}

In the server's local configuration, set codex_backend.enabled=true and set launcher to the installed absolute launcher path and launcher_sha256 to its reviewed SHA256. Enable model_agent for the intended project, provider ollama, and opt in to guarded source writes where appropriate. The launcher uses a private network namespace, no host home/credentials, and a route/model-filtered relay to localhost Ollama. Do not use an unrestricted host shell or network fallback. The exact native binary, relay transport, namespace compatibility and local inference must pass a real end-to-end smoke test before activation; unit tests use a fake launcher and do not certify that environment.

## Supervisor workflow

1. codex.readiness and codex.baseline; get exact source hashes.
2. codex.start with a GPT work order: goal, revision, source_sha256, write_paths, steps, interfaces, prohibited, edge_cases, acceptance, required_outputs, escalation, evidence.
3. agent.status; inspect actual acceptance logs and codex.candidate_file for every changed file. If blocked, use agent.resume with precise corrective guidance. No implicit GPT API call.
4. codex.approve only after independent review and acceptance; apply checks source drift and candidate digest.
5. codex.cleanup is ownership-checked and idempotent. Successful workspaces are automatically removed; failed workspaces are retained for recovery unless explicitly discarded. Logs and session evidence are preserved.

The redundant custom agent execution loop, direct cloud/local chat decision protocol, delegation, and legacy model benchmark implementation are removed from this release. agent.start and supervisor.submit accept an exact codex_order; task.execute persists the same order and waits in REVIEW_PENDING or CORRECTION_PENDING until GPT explicitly acts. Legacy records remain readable and verifiable; never replay an old agent plan automatically. Rollback uses the previous approved release, not a second active runtime. Do not delete unmerged branches, retained audit evidence, or unrelated user work.


## Progress and native checkpoints (0.11.29)

- The initial native tool-step and wall-clock windows can extend on a new approved-path fingerprint or a new passing declared check for that state. Reads, changing logs, and returns to a previously observed state do not earn extra time. Independent acceptance still runs against the exact candidate.
- Each invocation including automatic continuations is capped at 1,000 tool steps and the lesser of three times the requested duration or 24 hours. No-progress, repeated-failure, cancellation, log, resource and permission stops remain in force.
- A recognized native context failure can resume from the exact retained session and scoped files if no tool is unresolved. A completed failed turn with repeated failures may receive alternate-strategy guidance. There are at most two automatic continuations, and another continuation requires fresh progress. Server restart leaves interrupted records for reconciliation, and historical agents are never replayed.
- Corrective resumes reject already-used guidance against the same scoped state. Independent checks with a recorded nonzero result are not rerun on the same candidate within the same work order. A scoped input change or a new reviewed work order is required.

## Automatic local model rotation

The reviewed setup enables the existing local model-maintenance scheduler at a
24-hour interval and opts the installed isolated launcher into managed 32K
model aliases. No worker can choose a remote inference provider. The controller
selects and verifies exact local model digests; the relay authorizes only the
model selected for that invocation. Old sessions retain their original pin.

Candidates are sourced from the official Ollama catalog/registry; the current twelve-case functional suite requires at least eleven passes and no regression, and existing
download and capacity limits apply. A candidate must run native Codex code
edits, independent hidden functional tests, and a two-turn session-resume test.
The baseline is measured on the same hardware in the same maintenance window.
A candidate cannot regress on a passed baseline case; quality ties require at
least 20% lower elapsed time, and a quality improvement may be up to 50% slower.
Registry-only promotion does not replace the launcher or restart the server.

The previous model is retained for rollback for at least seven days and until
three independently reviewed real tasks are accepted under the new model. After
stabilization, exact owned tags are removed only when no recoverable session,
current model, resident model, or active development task refers to them. The
initial Qwen source tag is explicitly recorded by the local setup as an
authorized retirement target. Unowned local tags are never deleted. An earlier
model remains available until these gates pass. Three consecutive native
inference failures can trigger rollback while the rollback pin is valid.

The schedule is opportunistic: model maintenance yields to active development.
The actual future download, model promotion and retirement paths require
runtime verification on the host; unit tests alone do not certify them.


## Native runtime audit and production evidence — 2026-12-03

Reference: upstream [Codex repository](https://github.com/openai/codex) and [OpenAI's Codex platform integration guidance](https://developers.openai.com/blog/codex-as-a-platform). The supported interface is noninteractive native Codex exec, rather than a separate inference loop or an implementation of the full Codex desktop product.

| Capability | Owner / production evidence |
| --- | --- |
| Version and executable integrity | Native codex-cli 0.173.0 reported by local activation. The local launcher checks the configured native ELF SHA256 on every run; no npm wrapper, unpinned executable, or cloud inference fallback. |
| Agent loop, shell/file tools, task context | Upstream Codex exec with JSONL output; real local source edits independently verified through MCP. |
| Session continuation and cancellation | Native session ID reused on corrective resume; previous approval rejected; actual process cancellation and ownership-checked cleanup verified. |
| Compaction | Upstream runtime configured for 32768 context / 24576 auto-compaction limit. A forced threshold-crossing stress test has not been performed. |
| Approvals and sandbox | Pinned private launcher, restricted Ollama relay and Codex sandbox; external GPT approves exact candidate hash and independently verified tests. Native workers receive no host broker/MCP approval authority. |
| Durable task orchestration | Production v0.11.27 task c4868f07d8957245b5759acd34bac28f succeeded only after both independent checks and GPT approval; original project baseline restored. |
| Runtime cleanup | v0.11.28 removes the duplicated Python coding loop/direct model protocol. Prior releases remain rollback evidence, and historical task records stay queryable. |
| Model management | Registry initialized to exact Qwen 32K alias digest and original model digest; future promotion/retirement requires native benchmarks and stabilization. Synthetic promotion/rollback/retirement regression tests passed. No real better-model promotion is claimed. |

The production release 82075d97510859527ff68d139054199938fe0767b925074950580090da3642eb succeeded with version 0.11.28, 220 repository regression tests and 105 installed-runtime tests. The main MCP tool contract remains 44 tools. The native CLI is the only coding agent runtime; the independent build/test/workflow/host-broker infrastructure is not an alternate coding engine.

Interactive terminal UI, Codex app-server/SDK streaming interfaces, remote MCP connections from the worker, cloud/IDE features, unrestricted network and privileged operations are not exposed by this integration. They must not be represented as verified feature parity. GPT is invoked by the supervisor conversation or an authorized automation, not an implicit cloud API callback. A historical blocked task is evidence of an unresolved older attempt, not an active native runtime fault; reconcile its current project state before issuing new work.

Post-deployment native-only compatibility check: agent `51954cb4fbf3423bbbded9773879283d` succeeded with independent acceptance `f9eaf51aeaa24ad6ab19c9696348c6f5`, exact GPT approval, no source changes and automatic cleanup. Four registered projects passed readiness; this does not certify each project's own feature acceptance.
