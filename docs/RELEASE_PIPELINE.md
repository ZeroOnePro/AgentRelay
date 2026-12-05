# Unified release acceptance contract

Do not change the deployed supervisor or local authority via a sandbox job.
Use the existing isolated pipeline, artifact inspection/export, scoped host
operation and production readback capabilities. The exact installed runtime
must be reconciled with its Git source before editing core server code.

## Acceptance stages and evidence

| Stage | Required evidence |
|---|---|
| Source | Exact Git commit for published releases; explicitly identified snapshot for dirty worktrees, never describe it as a committed release |
| Dependencies | Lockfile/runtime/approved offline bundle identity; no implicit download or mutable dependency substitution |
| Build | One successful job for tests and packaging; immutable artifact SHA256 and size |
| Runtime | Exercise the exact packaged artifact using synthetic data; same application contract as candidate verification |
| Admission | Receipt and artifact from the same successful noninteractive project job; verified hashes and pinned contract; receipt first, artifact second |
| Candidate | Build once, resolve exact base digest, verify artifact bytes inside the image, run the pinned synthetic fixture in the candidate image with no production credentials, mounts or network |
| Security | Complete scanner coverage and reviewed vulnerability policy; backup/restore and ledger preservation where required |
| Cutover | Deploy the verified image ID, never rebuild between verification and cutover; retain previous image and exact rollback information |
| Readback | Independently confirm actual running identity, authenticated route and application invariants; separately track physical-device/provider verification |

A preflight receipt is evidence, not an authorization token and not a claim of
Docker verification. A job passing unit tests is not release readiness. A
successful artifact export is not a deployment. Keep the previous live service
until candidate checks are successful. Preserve all operator-approved authority.

## Failure handling

Record the failed stage, fixed reason code, input fingerprint and actual state.
A deterministic failure is not retried with identical artifact and contract.
Transient readiness failures may be retried only before live mutation and
without weakening preflight/security requirements. Once cutover starts, stop
automatic retries until rollback or successful readback is verified.
Never mask failures with catch-all success or broad host privileges.

## Generic orchestration

1. Use project_profile and exact dependency bundle discovery.
2. Use run_pipeline or run_with_dependencies for dependent checks in one snapshot.
3. Inspect the artifact and receipt in that successful job; export only the reviewed pair.
4. Use the project-approved candidate supervisor or exact approved release request.
5. Read actual independent production status. Preserve distinct states for source,
   preflight, candidate runtime, security, cutover, readback and device verification.

Projects with different build stacks supply their own application fixture and
adapter; do not introduce project names or stack-specific branches into the MCP
core. Native app/device installation is not equivalent to Docker deployment.
BudgeBook implements a paired artifact/receipt protocol; its legacy unverified
export name is intentionally not a trigger for the new supervisor.

This contract does not change existing installed permissions. New host authority
still requires explicit local approval. Existing dirty checkouts and the installed
server version must be reconciled before publishing or replacing any live core.
