# Existing-project experiments

These are examples, not core configuration. Run from a new ChatGPT conversation with the WSL Dev Harness plugin attached after approved deployment. Start by confirming the actual server_info version and both capability_catalog and invoke_capability are callable. Use the same tools for any other project.

## General experiment prompt (copy into chat)

"Use WSL Dev Harness for this project. First inspect the actual local Git state, AGENTS.md/CLAUDE.md if present, manifests, available runtimes and recent relevant tests. Preserve all existing changes. Create a persistent checklist and complete independent steps in parallel. Run baseline tests in isolated snapshots; distinguish failures from missing environment prerequisites. Do not alter the working tree until the baseline and intended changes are understood. For an implementation experiment, produce and test a patch in a sandbox, then show the evidence and review the exact files before applying or committing. Do not force-push, overwrite personal files or replay failed work. Use the stable capability API when available. Report actual job IDs and verified results separately from blockers."

## Suggested trials

| Project | Initial experiment | Baseline observed before v0.7.0 deployment |
| --- | --- | --- |
| fifa16 | Inspect current control code and tests; run python3 tests/test_special_stats.py; then investigate a specific feature or regression in an isolated snapshot. | PASS: 2,172 card gameplay attributes, both documented KO batches; not an actual IPA or device test. |
| planeat-choice | Run python3 -m unittest -v test_menu_selection test_menu_traversal. Investigate menu traversal with synthetic data only; do not publish or access an emulator/account. | PASS: 10 tests. Local tree has uncommitted changes. |
| BudgeBook | Run gradle --offline --no-daemon test and diagnose compiler failures without modifying the working tree. | FAIL: existing merge-conflict markers in CollectorApplication.java (32 compiler errors in the run). Resolve conflicts only as an explicitly scoped follow-up; no broad reset or stash. |
| AI-Agent-Study | Inspect automation/tests and run offline unit tests with synthetic fixtures; no actual video publishing or account access. | Not verified in the latest run. |
| Harness | Inspect AGENTS.md and current docs, identify discrepancies or missing checks; use a read-only review first. | Not verified in the latest run. |

Use project profile and runtime inventory for general discovery. A workflow may contain independent steps and explicitly ordered dependencies. Because steps have separate snapshots, keep dependent filesystem operations in one pipeline. Keep external inputs, credentials and toolchain registration under operator control. Do not interpret a successful unit test as proof of end-to-end deployment.

## Compare with Codex

Give both systems the same commit/working-tree baseline, goal, acceptance tests and permissions. Use a disposable branch or snapshot. Measure: tests passed, regressions, code quality, wall time, operator interventions, rework, and whether state survives client disconnect. Do not compare model intelligence using different tasks or unrestricted permissions. If a test requires installing dependencies, private data, a real device or a browser, record the missing prerequisite instead of replacing the test with a weaker claim.

## Real Ollama integration — 2026-11-28, deployed v0.9.0

Baseline model: qwen3.6:35b-a3b-coding-mtp-q4_K_M, SHA256 6f7983cafbe272cbdd2d3e88a55bc1ff2e7677cd304e4cecbdb05584d7a69649, 8K configured context. Each synthetic trial used new temporary files in the locally enabled AI-Agent-Study workspace; existing curriculum files were not modified. Temporary source files were removed by exact SHA256 after review. Independent acceptance commands were fixed by the supervisor, not edited by the model.

| Attempt | Agent ID | Status | Wall seconds | Calls | Input tokens | Output tokens |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Single-file baseline worker | f7751d499f824999a847ec39c93be2ae | blocked: incorrect tool name | 47.40 | 3 | 4653 | 99 |
| Single-file resume | 449f33dd81e5426899e27532de69f741 | succeeded | 7.27 | 3 | 5368 | 231 |
| Two-file baseline worker | eea6f0af9d294e4a979537412ff34c94 | blocked: invalid action envelope | 32.43 | 3 | 4644 | 72 |
| Two-file resume | 63d6b3fd42ef42d2bf604d48fee315fc | succeeded | 14.97 | 5 | 10877 | 522 |

- Single-file red job: 49746bd1a494450eb18377e1ab211086; green job: a1a1ca46b4c444068f0e11f0837992cc (SMOKE_ACCEPTANCE_PASS). Supervisor provided the exact code correction in the resume, so this is protocol/patch execution evidence, not independent root-cause performance.
- Two-file red job: 795eeb155fd249d2b686a82d55954c21; green job: f2d763ca71d1434d97a0a025d88d3060 (MULTIFILE_ACCEPTANCE_PASS). Supervisor corrected the envelope only; the local model derived the source changes and passed all six assertions.
- Live model maintenance ran and reported unchanged / No new eligible candidate. The initial model was pinned with its exact digest. Promotion and rollback are covered by synthetic tests; no real candidate was promoted in this run.
- Wall time includes tool calls and tests and is not a decode-throughput measurement. Initial standalone six-token generation was slow (1.07 decode tokens/s); warm agent execution was substantially faster. GPU memory pressure remains a possible factor, not a confirmed root cause. The local model-diagnostics.py helper separates cold/warm load, prefill and decode at 4K/8K; run only while all agents/maintenance are idle.
- v0.9.1 source remediation: use consistent file.read naming, constrained JSON response schema, compact tool signatures, timing metrics, and model discovery reason counters. Source suite: 97/97 passed. This source release must still be locally approved, deployed and tested against the actual Ollama model. Benchmark gate version is 2 because the response protocol changed. GPT usage reduction has not yet been measured against an identical direct-MCP control task.

## Deployed v0.9.1 follow-up — 2026-11-28

Remote server_info verified 0.9.1, deployment e9c4b4142d2d5d50afd02075dcd82278cc64a817c4b7994ffa85898b9f402686 succeeded, same MCP catalog. Repeat two-module fixture at identical original hashes with no supervisor correction: agent 2f93bd91bcdf440b9dd5f9f1113cd433, baseline failed job d78ae7ca3d9a41c1a8ace0e700c01f6e, final acceptance 162dab68953f4e8fb26599818af00c5c succeeded (six assertions). Both source changes reviewed; fixtures deleted by exact SHA256. Two premature finish attempts failed independent acceptance; agent self-corrected without GPT intervention. 28.861 s wall, 8 calls, 14896 input / 992 output tokens, 61173 request bytes, 27.096 s model calls, 0.008717058 s load, 13.986407 s prefill, 12.760910 s decode (77.74 output tokens/s). Compared with v0.9.0 blocked + resume (47.395 s, 8 calls, 15521 input / 594 output tokens), wall time fell 39.1%, input tokens fell 4.0%, total local tokens fell 1.4%; one trial, no matched cold-cache controls. Schema serialization check job c7d7f21175a44ece91affb050ecaa912: 4349 full bytes vs 1853 compact bytes (57.39% reduction), not an actual GPT billing/token metric. Model management retains Qwen; no live promotion or rollback tested. Actual GPT token consumption is not exposed by MCP, so no claimed GPT token reduction percentage.

## Deployed v0.10.0 evidence and v0.11.0 remediation — 2026-11-28

Deployment ede3bdf71866da26763dd4651d52e109a4b84046b08de741f717d62ff39fc237 succeeded, remote 0.10.0 and same 44-tool MCP schema. Live supervisor.route classified intermittent race as supervisor and simple Python as local. Disposable two-step restricted-write escalation agent ea96df4d19aa4276a922e1670a4d651d failed original acceptance de12055b4618434e93db0cb41b403748; GPT fetched inbox/handoff, patched fixture, reran original acceptance job 793baef44c2f4b14ae602931de6bfc6a (ESCALATION_ACCEPTANCE_PASS), resolved the record and deleted fixture by exact hash. This was deliberate scope restriction, not evidence of inability on a complex problem. Live context.search retrieved FIFA16 input-release files; context.memory retrieved previous attempts. GPU snapshot during worker execution: 16303 MiB total, 15773 MiB used; Ollama size 13718897291, size_vram 13515567920 bytes (98.5% reported residency), context8192. GPU utilization is a point sample, not average.

Model comparison v2: Qwen3.6 35B 8/8, 57.34 s, 3626 tokens; Qwen3.8 27B 8/8, 189.92 s, 3269 tokens; unchanged due to improvement gate. Explicit gpt-oss:20b request was denied by six-hour policy; no new model was installed or compared. v3's twelve-case suite is implemented, not yet run live. FIFA16 test_special_stats.py succeeded (job 42de784fd2c24c85a8b8668d362fb1c2), planeat-choice selection/traversal 10 tests passed (56d92cc21dcc46579fb8ff24cd584afa). BudgeBook baseline failed on existing merge conflict; conflict files subsequently merged and host user staged them. Subsequent sandbox compile failed because EasyCredentials.java is filtered by existing filename policy; host wrapper result not yet reported. No bank data or live authentication used. Browser prerequisite job d41eb659784f4d0b853017d0aaec30fb reported Playwright absent and Chromium unavailable.

Real-project NutriPilot test-writing agent 509fba679c2444e88ccbe2a9fc8a5be4 falsely declared creation of test_harness_calendar_trial_20261128.py; no source changes recorded; original acceptance dc43caf38a2a46db8526363c56dc4dc6 failed ModuleNotFoundError; third model response ended in generic ValueError (actual raw response not retained, exact validation failure unknown). v0.11.0 introduces required output checks, bounded protocol correction, no-progress detection, typed diagnostics, durable delegation evidence, context.pack, supervisor.metrics, GPU candidate ordering and browser readiness. Source regression run c1eaaf252a4448cda8ae821fe45d8cca passed 111/111. First two new unit test failures traced to mock run_pipeline causing unsupported annotation inspection (trace job b689c0b54cfa4822939cb7fe4012b79a); test fixture mock corrected, production validation was not weakened. Repeat real-project task after deployment before claiming reliability improvement.
