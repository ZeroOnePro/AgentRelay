# Native Codex + Qwen migration (0.11.25)
 
This candidate uses upstream Codex CLI for the agent loop. GPT authors structured work orders, reviews exact diffs and test evidence, and approves guarded writes. Qwen is the local inference model, not the final approval authority. No cloud fallback is configured.

## Local activation gate

The existing deployment supervisor pins its own executable, installer and upgrade scripts. This migration changes those files and the release manifest. Do not merge into trusted main until the local deployment authority has been re-reviewed and re-pinned using its supported operator workflow.

Install an operator-reviewed native Linux Codex binary (not the npm shell wrapper), bubblewrap, iproute2 and socat. Copy the reviewed codex_launcher.py to a private local path outside both the project and server state roots, chmod 700, and create its companion codex_launcher.json (chmod 600) with the exact absolute binary path, SHA256, and installed Qwen model:
 
    {"codex":"/absolute/native/codex","codex_sha256":"<verified binary digest>","model":"<installed Qwen tag>"}

In the server's local configuration, set codex_backend.enabled=true and set launcher to the installed absolute launcher path and launcher_sha256 to its reviewed SHA256. Enable model_agent for the intended project, provider ollama, and opt in to guarded source writes where appropriate. The launcher uses a private network namespace, no host home/credentials, and a route/model-filtered relay to localhost Ollama. Do not use an unrestricted host shell or network fallback. The exact native binary, relay transport, namespace compatibility and local inference must pass a real end-to-end smoke test before activation; unit tests use a fake launcher and do not certify that environment.

## Supervisor workflow

1. codex.readiness and codex.baseline; get exact source hashes.
2. codex.start with a GPT work order: goal, revision, source_sha256, write_paths, steps, interfaces, prohibited, edge_cases, acceptance, required_outputs, escalation, evidence.
3. agent.status; inspect actual acceptance logs and codex.candidate_file for every changed file. If blocked, use agent.resume with precise corrective guidance. No implicit GPT API call.
4. codex.approve only after independent review and acceptance; apply checks source drift and candidate digest.
5. codex.cleanup is ownership-checked and idempotent. Successful workspaces are automatically removed; failed workspaces are retained for recovery unless explicitly discarded. Logs and session evidence are preserved.

Legacy agent.start is disabled once codex_backend.enabled is true. Keep the legacy runtime and rollback package until actual local Codex inference, resume, cancellation, apply, cleanup and deployment rollback have been verified. Never delete unmerged branches or unrelated user work. This candidate is not evidence that production has been migrated.
