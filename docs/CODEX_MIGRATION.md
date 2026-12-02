# Native Codex + local model migration (0.11.28)
 
This candidate uses upstream Codex CLI for the agent loop. GPT authors structured work orders, reviews exact diffs and test evidence, and approves guarded writes. Qwen is the local inference model, not the final approval authority. No cloud fallback is configured.

## Local activation gate

The existing deployment supervisor pins its own executable, installer and upgrade scripts. This migration changes those files and the release manifest. Do not merge into trusted main until the local deployment authority has been re-reviewed and re-pinned using its supported operator workflow.

Install an operator-reviewed native Linux Codex binary (not the npm shell wrapper), bubblewrap, iproute2 and socat. Copy the reviewed codex_launcher.py to a private local path outside both the project and server state roots, chmod 700, and create its companion codex_launcher.json (chmod 600) with the exact absolute binary path, SHA256, and installed Qwen model:
 
    {"codex":"/absolute/native/codex","codex_sha256":"<verified binary digest>","model":"<installed 32K alias>","context_window":32768,"allow_model_rotation":true}

In the server's local configuration, set codex_backend.enabled=true and set launcher to the installed absolute launcher path and launcher_sha256 to its reviewed SHA256. Enable model_agent for the intended project, provider ollama, and opt in to guarded source writes where appropriate. The launcher uses a private network namespace, no host home/credentials, and a route/model-filtered relay to localhost Ollama. Do not use an unrestricted host shell or network fallback. The exact native binary, relay transport, namespace compatibility and local inference must pass a real end-to-end smoke test before activation; unit tests use a fake launcher and do not certify that environment.

## Supervisor workflow

1. codex.readiness and codex.baseline; get exact source hashes.
2. codex.start with a GPT work order: goal, revision, source_sha256, write_paths, steps, interfaces, prohibited, edge_cases, acceptance, required_outputs, escalation, evidence.
3. agent.status; inspect actual acceptance logs and codex.candidate_file for every changed file. If blocked, use agent.resume with precise corrective guidance. No implicit GPT API call.
4. codex.approve only after independent review and acceptance; apply checks source drift and candidate digest.
5. codex.cleanup is ownership-checked and idempotent. Successful workspaces are automatically removed; failed workspaces are retained for recovery unless explicitly discarded. Logs and session evidence are preserved.

The redundant custom agent execution loop, direct cloud/local chat decision protocol, delegation, and legacy model benchmark implementation are removed from this release. agent.start and supervisor.submit accept an exact codex_order; task.execute persists the same order and waits in REVIEW_PENDING or CORRECTION_PENDING until GPT explicitly acts. Legacy records remain readable and verifiable; never replay an old agent plan automatically. Rollback uses the previous approved release, not a second active runtime. Do not delete unmerged branches, retained audit evidence, or unrelated user work.


## Automatic local model rotation

The reviewed setup enables the existing local model-maintenance scheduler at a
24-hour interval and opts the installed isolated launcher into managed 32K
model aliases. No worker can choose a remote inference provider. The controller
selects and verifies exact local model digests; the relay authorizes only the
model selected for that invocation. Old sessions retain their original pin.

Candidates are sourced from the official Ollama catalog/registry; existing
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
