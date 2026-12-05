# Architecture — v0.11.28

## Current architecture

GPT owns design, exact scope, acceptance and review. The stable 44-tool MCP service persists work orders and delegates execution to upstream Codex CLI 0.173.0. A locally pinned launcher starts the native binary in a private bubblewrap namespace. A restricted relay reaches only local Ollama inference for the selected model; no host credentials, arbitrary network, broker authority or live source mounts are available.

The controller verifies Git revision, snapshot digest and exact write paths. It snapshots source into a task-owned workspace, runs native Codex, checks the candidate diff against scope and required outputs, and starts independent acceptance jobs against the exact candidate. It persists review_pending / REVIEW_PENDING, requires external GPT approval bound to the reviewed digest, verifies live source has not changed, applies guarded writes, and cleans the task-owned workspace. Corrective resume reuses the native session and invalidates old approval and test evidence. CORRECTION_PENDING is not a runtime outage.

Model registry owns exact active and previous digest pins. The native benchmark runs twelve isolated functional coding cases plus two-turn session resume; candidate must pass at least eleven with no regression. Model rotation defers to development work, retains rollback, and removes only managed tags after stabilization and reference checks.

Native-only v0.11.28 removed the duplicate custom worker loop, direct chat decision protocol and legacy benchmark implementation. Historical job, agent, and task evidence remains readable. Deterministic builds, dependency staging, workflows, deployment and locally scoped host/Git/iOS brokers are independent infrastructure, not a second coding agent. See [migration and evidence](CODEX_MIGRATION.md), [security](SECURITY.md), and [architecture diagram](architecture.svg).

## Historical architecture notes

The following describes earlier releases and is retained for troubleshooting and rollback. In particular, v0.8–v0.11.0 model-provider, JSON action, delegation and retry-controller notes refer to the retired engine, not current capabilities.

ChatGPT calls a custom MCP plugin over the OpenAI Secure MCP Tunnel. The local tunnel client forwards to Streamable HTTP on 127.0.0.1:8769/mcp. The Python FastMCP service exposes guarded file operations, read-only Git inspection, and an asynchronous job queue. Jobs copy a project snapshot and run with bubblewrap. Job IDs enable polling, bounded log retrieval and cancellation. Local config selects projects, snapshot exclusions and resource policy; tunnel credentials are separate from the MCP process.

The worker pool is calculated once at startup as the minimum of CPU affinity minus reserve, available RAM minus reserve divided by the estimated per-worker memory, available disk divided by snapshot limit, and configured upper bound. It cannot prevent CPU/memory exhaustion and sets a startup concurrency ceiling; live admission checks can now reduce concurrent admission within this ceiling. For heavy builds reduce the cap or increase the estimate.

Optional read-only input files are exposed inside jobs at `/inputs/<label>`. Successful jobs can hash and export selected outputs to a locally configured directory, without mounting the destination in the sandbox.

## v0.3.0 development loop

Use `search_code` for bounded literal search, `apply_changes` for SHA256-guarded batches, `run_pipeline` for sequential commands in the same snapshot, `continue_job` to fork an executed job's sandbox, and `list_jobs` for occupancy. The weighted scheduler admits a job only if its requested slots fit the current startup capacity. Weights are scheduling estimates, not CPU or memory enforcement. A failed command stops a pipeline; a completed snapshot may be forked for diagnosis. Changes do not propagate back automatically.

A local operator may stage a JDK and Gradle distribution with `prepare-java.sh`; the sandbox mounts only that prepared runtime and optional read-only `modules-2` dependency cache. Systemd user services are optional. The GitHub connector may publish a separate remote commit, with local checkout reconciliation handled explicitly.

## v0.4.0 state and source reconciliation

A protected job index stores metadata atomically at queue, start, and completion boundaries. At restart, completed jobs and their logs remain accessible, while queued/running jobs are marked interrupted (not automatically replayed). `read_job_file` reads bounded text from an executed snapshot; `apply_job_changes` copies selected text files only from successful jobs after verifying both output and current-source SHA256. `make_directory` creates one directory at a time. `git_commit_branch` creates a commit on a new `harness/*` ref using a temporary index, explicit selected paths, the expected base HEAD and content hashes. It never checks out the branch, stages files in the user's index, or pushes. GitHub publication or locally approved push is separate.

## v0.5.0 execution and orchestration

`run_batch` validates independent requests and capacity before submitting jobs; a storage failure during submission can leave a partial batch, whose accepted IDs are returned. `wait_jobs` polls a group for up to 15 seconds. Dependent commands use `run_pipeline` or a successful job continuation. `cwd` is snapshot-relative and rejects traversal and symlinks. `run_terminal` allocates PTY-backed stdio in the existing isolated sandbox; input, resize, bounded output and cancellation operate by job ID. PTY jobs do not survive a server restart, do not grant host access, and do not promise full controlling-terminal job control. Dynamic admission uses live memory and free disk, bounded by the startup worker ceiling; it does not forcibly stop jobs when pressure increases.

Docker integration uses a separate local approval path. The remote request contains the project, context, exact Dockerfile hash and requested RUN network mode. The local operator stages and fingerprints the context, approves the build, then the CLI invokes the daemon and records status/logs. There is no socket mount into sandbox jobs or unattended execution. The deployment script performs rollback and probes the restored release on upgrade failure.

## v0.6.0 universal development layer

Dynamic project registry: only fresh direct workspace children created by the server are admitted automatically. The persisted registry records root and directory identity; a replacement directory fails closed. Existing directory registration is local-only. Project profiles are manifest-derived and non-executing. Suggested commands run through the existing offline pipeline/worker, not a host executor.

Dependency request records bind a project, manager, manifest directory and exact content hashes. The local CLI reviews/rechecks the manifest hashes, fetches pip wheels or npm registry packages with lifecycle scripts disabled, and stores a bounded ZIP plus its SHA256. The server reads ready records without reloading configuration and mounts only the selected verified bundle read-only for the dependency job. Installation and user-selected commands occur in the same disposable snapshot. Reuse is bound to the project and manifest bytes, not a global writable cache. Other ecosystems retain explicit staging/provisioning.

Task records persist checklist descriptions, revisions, status and job IDs. Passed steps require successful jobs from the same project. This is an evidence ledger, not an autonomous background agent. Web checks run the application and loopback HTTP/optional headless browser together inside a job; no host port forwarding or browser sandbox disabling. GitHub creation/clone/push are explicitly local operations, not new remote credential capabilities.

## v0.8.0–v0.9.0 model worker and lifecycle

The opt-in agent loop selects an explicitly configured OpenAI or local Ollama provider; it does not automatically fall back to the cloud. Each new Ollama agent pins its model name and manifest digest, and verifies the pin on inference. The supervisor provides acceptance commands and exact writable paths; model completion alone does not establish success.

A locally enabled periodic maintenance worker discovers official Ollama coding/agentic model tags, checks registry manifests and resource budgets, and compares one eligible candidate with the current model on the same isolated eight-case coding suite. A candidate must preserve every baseline success, pass at least seven cases, and improve quality or reduce latency/tokens by the specified margin. Promotion atomically writes the active and previous model pins to the local model registry. Unknown candidates, failures and insufficient resources leave the active model unchanged. The scheduler defers while development work is active; new agent starts are temporarily unavailable during maintenance. A rollback is armed after promotion and triggers on three consecutive inference failures if the previous pin is still available. This is a bounded synthetic benchmark rather than a comprehensive real-project evaluation. The model.status and model.rollback capabilities expose the lifecycle without new MCP tools.

## v0.9.1 structured worker protocol

Actual v0.9.0 model trials found mismatched read tool naming and malformed action envelopes. Internal file.read now uses the stable file naming convention and validates the same typed arguments advertised to the worker. Ollama receives a constrained response JSON Schema; all providers are validated before dispatch. Compact signatures reduce repeated prompt size, while the server retains full argument schemas. Timing separates load, prefill and decode where the Ollama response provides durations. The benchmark gate is versioned because the response protocol has changed. See EXPERIMENTS.md for deployed v0.9.0 evidence and unverified v0.9.1 integration boundaries.

## v0.10.0 supervisor handoff and retrieval

The advisory router uses explicit risks, goal patterns and bounded write scope. supervisor.submit launches local work only on the local route. Blocked agents remain durable, and the inbox suppresses superseded or resolved records. Handoff contains bounded current source excerpts, hashes, original acceptance, historical attempts and owned logs. GPT can use scoped primitives and verify the original acceptance via supervisor.verify, then close the item using that successful job ID. No automatic ChatGPT callback or new paid API integration is assumed. Context search ranks bounded source excerpts and can optionally rerank using an explicitly configured installed local embedding model; no remote embedding provider. Historical task memory is evidence, not authoritative current source. Read-only subagent batches execute serially to respect one local inference device. Browser E2E uses bounded Playwright interactions in the existing isolated loopback job environment. Actual availability depends on local runtime installation.

## v0.11.0 reliability controller

Required outputs are an optional subset of the supervisor-approved write paths; the controller refuses premature finish when an output is missing or unreadable. Independent acceptance commands remain authoritative. Invalid model protocol responses are rejected and corrected within the same step budget (three consecutive failures escalate). Provider outages remain distinct from protocol errors. The controller uses exact approved source hashes to block unchanged-source repeated acceptance failures. It keeps typed failure evidence and bounded read-only delegation results. Context packs combine ranked current source and previous evidence; semantic reranking remains explicitly local and opt-in. Metrics count local usage, not GPT billing. GPU-size preference changes discovery ordering only; benchmark correctness and timing gates remain unchanged.

## v0.11.0 supervisor-only host and remote brokers

Host file operations use explicitly registered project-scoped Desktop/Downloads roots, pinned directory identity, descriptor traversal with no-follow, bounded file types, regular single-link file checks, and exclusive new output creation. Destructive operations are persisted exact requests and executed only by the local preflight approval CLI. Git read operations target an exact locally registered GitHub repository via an isolated protected bare cache, a fixed transport and approved auth mode. Writes require exact commit and local approval; pull transfers cached objects and fast-forwards a clean matching branch, push transfers reviewed local objects into the protected cache and performs non-force push plus remote ref verification. Conflict staging is explicit and hash guarded. No Local Worker or sandbox authority is expanded.

## v0.11.1 host input data plane

Host Broker -> SHA256-verified job-private staging -> individual read-only /inputs mounts -> offline build pipeline -> existing successful artifact export. The input data plane is distinct from the project snapshot and excludes generated directories exactly as before.

## v0.11.2 trusted-main release discovery

Independent local timer -> fixed GitHub main -> descendant check and pinned deployment-authority hashes -> immutable release manifest -> existing deployment queue -> idle/drain/preflight/rollback/readiness. Operator opt-in is separate from editable workspace and MCP. Agent/workflow/model activity is included in the idle gate; ordinary runtime releases are automatic after the grant. Supervisor and installation authority changes still require local review.


### Executable tasks

Use the stable capability catalog to call **task.execute** once with the project, goal, caller idempotency key, runner and acceptance plan. The response contains a persistent Task ID. The scheduler reserves the runner ID before starting it and reconciles committed runner/job evidence on restart. Retrying the same request returns the same Task ID. Changing its specification under the same key returns a conflict.

For a model agent set **runner** to **agent** and provide caller-owned **acceptance** commands and a bounded **write_paths** list. The supervisor routing policy still applies. For an explicit sandbox DAG use **runner=workflow**, **workflow** and **acceptance_steps**. All DAG nodes must feed a designated gate. Use a single pipeline when a step depends on files generated by an earlier command. Each optional **outputs** item binds a gate step ID, a work-root-relative artifact path and an exact SHA-256. Agent output items use the gate ID **acceptance**.

The state journal records planning, scheduling, execution, acceptance verification and the final result. The validator requires a successful same-project job with exit code zero and checks each required output against its expected hash. **task.executions** lists projects' execution records, jobs, progress timestamps and blockers. **task.status** retrieves the existing checklist and its execution record. The scheduler records no estimated percentage.

Use **task.create** for a checklist. To opt a specific existing checklist into execution, call **task.execute** with its exact **task_id**, project and goal. Use **wait_for_user** for work that depends on operator input. **task.resume_execution** makes an explicit retry after review and preserves the earlier attempt. A worker interruption records the known evidence and leaves side-effecting actions for review. Unclaimed scheduler reservations resume automatically. Deployment uses the existing drain policy and defers dispatch until admission reopens.

**supervisor.pending** lists stopped executions with **task_id**. Pass that ID as **agent_id** to **supervisor.handoff** for the execution's evidence. An explicitly resumed task can be resolved through **supervisor.resolve** after its original acceptance gates pass. Model recovery and the handoff journal run locally. Integration with an external model requires separate local configuration.


## Conversational orchestration and provider extension

The authenticated dashboard now separates conversational inference from worker selection. A trusted ProviderRegistry registers typed provider descriptors with roles, capabilities, readiness callbacks, priorities and invocation callbacks. The default primary provider is the pinned GPT planner; the registered write-capable adapter is Codex OSS using its locally approved Ollama inference pin. Selection excludes unavailable providers and unsupported capabilities. No chat payload or model output can import or register code. A new provider must be registered by trusted application code and supply the appropriate guarded runtime adapter; selection alone does not authorize a new execution backend.

Ordinary questions return the primary model's answer without task creation. Current-project lookups use the existing authenticated snapshots and bounded read-only context capability. At most three read-only tool rounds are permitted; retrieved data cannot initiate an execution. The exact work-order fingerprint, candidate SHA-256, independent test evidence and approval requirements are unchanged.

For authenticated dashboard conversations, the server keeps project-bound history in a private SQLite database under dashboard state (mode 0600, private parent). It retains up to 30 turns per conversation and expires records after 30 days; expired rows are purged on writes. A revision check rejects stale concurrent appends. Browser storage contains only the conversation identifier and project/task preferences, not the transcript. Reload retrieves stored user and assistant messages; the last 24 messages are supplied to the primary model within bounded lengths. This is the dashboard's own history, not ChatGPT account memory. Do not enter credentials or secrets in chat; supplied message text is persisted and can be sent to the configured primary provider. Drafts and approval tokens are not persisted as chat messages.

The provider discovery endpoint exposes registered roles, capabilities and readiness, not credentials. Readiness is not evidence of a real successful inference or execution.

## Provider execution and independent review

The common candidate controller now registers Codex OSS, direct Ollama and Claude Code adapters. Native Codex retains the existing pinned isolated launcher. Direct Ollama sends a bounded structured patch request to the already approved loopback model and never runs model-authored commands. Claude Code uses the same scoped patch contract through a separately installed, SHA-256-pinned local launcher. It requires explicit project opt-in for external source transfer, and independent source-write permission. The controller receives only the model's bounded proposed replacements, validates the exact per-file source hash and approved scope before writing the private candidate, then uses the existing independent acceptance, candidate review, guarded apply and finalization. A worker cannot apply a patch to the live source or approve itself. Direct Ollama and Claude are deliberately inference-only workers rather than full native tool loops; tasks needing tools should use Codex.

The GPT classifier requests task capabilities rather than a vendor. A capability match selects a ready permitted adapter. The provider list and task graph are rendered from registered metadata. Existing MCP native compatibility names retain their meaning. To add an executor, implement the trusted adapter policy/turn contract and register it with the controller during application initialization; the registry, planning flow, candidate review and dashboard graph do not need a vendor-specific branch.

The local configuration key execution_providers.max_parallel allows 1–4 independent project workers (default 1). Resource-group admission permits only one local GPU worker (Codex and Ollama share that group) and one Claude group worker at a time. Same-project write jobs remain serialized to protect the full-snapshot baseline. This is cross-project concurrency, not simultaneous same-project editing or automatic multi-task decomposition.

If dashboard.auto_review.enabled is true and the project is explicitly listed, the scheduler admits one independent GPT reviewer using the existing pinned GPT planner binary. It supplies the original order, complete bounded diff and independently recorded acceptance evidence. A matching candidate hash and explicit approval are required; a scoped rejection can issue a bounded corrective resume. Oversized or invalid evidence, unavailable authentication, and interrupted review remain manual. The review claim is persisted before inference and is not replayed automatically for the same candidate. No worker model reviews its own candidate. This local opt-in also authorizes the bounded review evidence to leave the local machine.

Claude configuration must be completed locally before readiness. The launcher interface is a fixed invocation LAUNCHER --model MODEL, with the bounded JSON request on stdin and only a JSON object {"changes":[{"path":"...","before":"SHA256 or NEW","text":"complete replacement"}]} on stdout. The launcher must be outside project/state roots, owned by the operator, non-group/world-writable, and explicitly pinned. Use the reviewed helper claude_scoped_launcher.py as a starting point, install and authenticate a dedicated Claude Code environment locally, review actual restrictions/managed settings, then enable the exact project. Do not transfer corporate/proprietary code to a cloud provider unless authorized. No credentials are placed in project source or remote tool responses.

Unit tests use mocked inference and a synthetic pinned launcher. They do not establish actual Claude authentication, live direct Ollama performance, actual automatic GPT review, browser operation or production deployment. Account-wide ChatGPT memory is not accessible through the planner. Full same-project multi-agent decomposition and merging are not yet implemented.
