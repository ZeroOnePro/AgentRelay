# Existing-project experiments

These are examples, not core configuration. Run from a new ChatGPT conversation with the WSL Dev Harness plugin attached after the v0.7.0 deployment and one schema refresh. Start by confirming server_info version 0.7.0 and both capability_catalog and invoke_capability are callable. Use the same tools for any other project.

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
