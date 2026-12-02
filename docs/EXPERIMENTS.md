# Existing-project experiments

## Current production evidence — 2026-12-03 (v0.11.28)

- Real native Codex + Qwen 32K source edit and same-session resume passed; incorrect candidate approval was rejected. Seeded acceptance failure was repaired in the original native session.
- Durable task c4868f07d8957245b5759acd34bac28f passed both independent acceptance jobs (87e30e0cc778428e8905d1c7123c78d2 and 16d075ae26a04adcac07ea0308a91b0b) and exact GPT approval. Temporary file removed; original baseline restored.
- Native-only production release 82075d97510859527ff68d139054199938fe0767b925074950580090da3642eb succeeded: 220 regression tests, 105 installed tests. Post-deployment agent 51954cb4fbf3423bbbded9773879283d completed read-only native acceptance f9eaf51aeaa24ad6ab19c9696348c6f5, GPT approval and task-owned cleanup.
- Four existing projects returned readiness; actual end-to-end code edits used disposable fixtures in AI-Agent-Study, not all project feature builds.
- Model registry initialized to exact 32K Qwen digest. New candidate promotion/retirement and forced context compaction stress are not yet real-host verified.

Use the current structured GPT work-order procedure in [README](../README.md) and [migration](CODEX_MIGRATION.md) for new experiments. The following are historical trials of prior versions, including the removed custom engine.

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

## v0.11.0 host/Git broker extension — 2026-11-28

New supervisor-only capabilities: broker.status/request_status; host.list/inspect/read/create/import/export/request/replace_request; git.remote.refs/fetch/request; git.conflicts/resolve_request. Local CLI registration and per-operation destructive approval added. Regression pipeline 9e6e0249298740d399e56329c0a8d20b succeeded, 117/117 tests, release 5505f5b19e8fd114fd2cbe04fd61adfa058fa122f42b4dcb05ddcdbbd7224800. Tests used disposable local directories and actual Git repositories for clean fast-forward, dirty worktree rejection and selective conflict staging, plus mocked remote network and exact host file hash/approval checks. First run of the extended suite failed because the test /tmp filesystem is smaller than the 10 GiB cache threshold; only test disk capacity was mocked, production threshold unchanged. Actual Windows DrvFS and GitHub credential/remote push/fetch have not been exercised; local registration and deployment are still required.

## v0.11.1 input bridge — 2026-11-28

FIFA16 job 5ed971030a3b4722b0afa08d41b61bf4 failed with FileNotFoundError for /work/outputs/FIFA16_Offline_Test124_MatchHUD_Candidate.ipa while the original was present on Desktop and in the project outputs listing (Desktop size 1,428,174,770 bytes). Test125 also requires the same-stem verification JSON. This is an input visibility failure before the IPA build logic. Added supervisor-only per-job host input staging and read-only /inputs mounts. Regression job 4faf6cb665cd43dc88a1bcb4fcc7c749: 118/118 PASS, release 6db3ea9d4fdd382993632477e484e1f24a5409a450911163d8fc735242e7e2c2. Fixture test verifies excluded directory stays excluded, two selected files stage correctly, exact hash rejection, cancellation, cross-project and duplicate-label rejection, and capability access. Real Windows IPA transfer and actual Test125 build remain pending approved deployment.

## v0.11.2 deployment policy

Source regression job 46771d0904894ae29b36562e2def7834 passed 123/123; release manifest 824618b657c41d31aab3e4e297ce32efe709d25af5ea388ff48ae9dd6474134d. Tests cover disabled-by-default policy, exact release staging, deduplication, pinned authority rejection, failed release non-replay, active agent/workflow/model protection, real local Git blob extraction and symlink rejection. Live auto-main activation and a subsequent unattended deploy are not yet verified. Prior v0.11.1 deployment succeeded and job 02cb752870cd4b5d89bbec3383d904fa verified actual 1,428,174,770-byte IPA and sidecar in read-only /inputs mounts (10.88 seconds). Local agent read-only smoke 05789bf36a5c4c3da9268d717e5fd192 succeeded with two calls, 72.13 decode tokens/s; not a complex development benchmark.
