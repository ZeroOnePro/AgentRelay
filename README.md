# WSL Dev Harness

ChatGPT → OpenAI Secure MCP Tunnel → WSL MCP server → isolated project operations with explicitly registered existing workspaces and automatically managed new projects. Designed for personal development on WSL 2/Linux without exposing a public inbound port.

## Quick start

1. Install WSL 2 Ubuntu, Python 3 (with venv), Git and bubblewrap (`sudo apt install python3-venv git bubblewrap`). Verify bubblewrap works on your distribution before granting command execution.
2. Clone this repository into a directory outside the project allowlist: `git clone https://github.com/ZeroOnePro/WSL-Dev-Harness.git ~/workspace/WSL-Dev-Harness`.
3. `cd ~/workspace/WSL-Dev-Harness && bash install.sh` (existing installations: stop server, then `bash upgrade.sh`).
4. Configure explicitly: `python3 configure.py --workspace ~/workspace --project MyProject --exclude MyProject:build --worker-limit 12`. Add `--project` / `--exclude` for each project. Use `--replace` only to deliberately replace an existing configuration.
5. Install OpenAI's official tunnel client (see [Setup](docs/SETUP.md)); create a separate tunnel and runtime key for this PC. Do not commit credentials.
6. Run `~/.local/share/wsl-dev-harness/start-server.sh`, then in a separate terminal `~/.local/share/wsl-dev-harness/start-tunnel.sh`.
7. Register or refresh the ChatGPT MCP plugin using that tunnel; in a new chat invoke `server_info` and `list_projects`. Confirm file and sandbox tools on a disposable test project before real development.

## Capabilities

42 MCP tools: server_info, list_projects, list_files, read_file, write_file, git_inspect, run_command, get_job_status, get_job_logs, cancel_job, delete_file, move_file, inspect_artifact, export_artifact, search_code, apply_changes, run_pipeline, continue_job, list_jobs, read_job_file, apply_job_changes, make_directory, git_commit_branch, run_terminal, terminal_write, terminal_resize, run_batch, wait_jobs, request_docker_build, get_docker_build_status, create_project, project_profile, run_project_action, create_task, get_task, update_task, run_web_check, run_with_dependencies, request_dependency_bundle, get_dependency_bundle_status, request_deployment, get_deployment_status. Weighted worker slots reserve capacity for heavy builds; pipelines retain files across commands and continuations fork a completed snapshot. Batch edits preflight all SHA256 values and attempt guarded rollback on failures (not filesystem-atomic). Guarded text edits require SHA256 or NEW; commands run in disposable snapshots with no network, no host credentials, and no changes propagated to the source. Git inspection is read-only. The startup worker ceiling is calculated from CPU affinity, available memory, disk space, and configuration. Live admission checks can reduce new job concurrency under memory or disk pressure. It is a sizing heuristic, not a per-process resource limit.

## Current limitations

No direct remote-triggered local Git push tool, crash-atomic multi-file transaction, Docker socket access, unrestricted Windows drive access, arbitrary remote network access, or unattended self-update. Local Git commits can be created on a new harness/* branch from explicitly hashed files without touching the original branch or staging index. GitHub connector publishing is separate; the local checkout may require reconciliation. Job metadata and logs survive server restarts; interrupted jobs are not replayed. Successful job output can be copied into source only by explicit guarded file selection. Optional local operator scripts stage JDK/Gradle and register systemd user services; actual runtime provisioning and service startup require a local setup. A local operator may configure a dedicated artifact export folder and explicit read-only input files, including files on a Windows drive. No broad host mounts are allowed. Builds requiring the other capabilities are not yet supported. Snapshot directories and logs are retained locally; monitor and prune state manually after jobs stop. Filename secret filters are not comprehensive; only allowlist projects whose readable contents may be sent to ChatGPT. Do not allowlist the harness installation, config or credential directories. See [security](docs/SECURITY.md).

## Tests

`python3 -m unittest -v` runs the local unit tests. `probe.py` verifies MCP discovery over localhost. Remote integration, concurrency, project builds, and sandbox enforcement must be independently verified on each target PC.

For an existing JDK/Gradle installation, `bash prepare-java-auto.sh BudgeBook` stages the matching runtime locally, without downloads. Run `bash deploy.sh` after configuration changes. For a local Git push, review the commit and use `bash publish-branch.sh PROJECT harness/NAME EXPECTED_COMMIT` locally; credentials never pass to the MCP server.

For multi-step development, follow [AGENTS.md](AGENTS.md): submit independent jobs together with `run_batch`, inspect them with `wait_jobs`, and continue until all requested acceptance criteria are met or a specific blocker requires operator action. `run_terminal` provides isolated PTY-backed input/output and resizing with a bounded lifetime; it is not a full host terminal or a process that survives server restart. `cwd` selects a directory within the snapshot.

Docker builds use a separate local approval workflow: create a request with the Dockerfile SHA256, run `python3 local-docker-build.py REQUEST_ID` locally, review and approve the staged context, and inspect status/logs through MCP. The Docker socket is never passed to a sandbox. `--network=none` limits Dockerfile RUN networking, not registry pulls or remote ADD; enabling RUN networking requires the same explicit local approval. No unattended local Docker execution is enabled.

`bash deploy.sh` now retains the prior release and attempts automatic restoration if the upgrade or readiness probe fails. Run `~/.local/share/wsl-dev-harness/.venv/bin/python smoke-mcp.py` locally after deployment to verify batch, pipeline, continuation and PTY through the actual MCP protocol.

## v0.6.0 — Universal development workflow

- Create a new managed workspace with `create_project` (initial Git commit and AGENTS.md). It is registered dynamically and recovered on restart; existing directories are never adopted or overwritten by this tool.
- Inspect any managed project or subdirectory with `project_profile`. Manifest-driven action candidates cover Python, JavaScript, Rust, Go, Gradle/Maven, CMake/Make, .NET, Ruby, Docker and static web. Use `run_project_action` for a detected action or `run_pipeline` for explicit commands. Tool availability is reported separately from language detection.
- For dependencies, `request_dependency_bundle` records the exact lockfile/manifest hashes. Review its metadata and approve locally using `python3 local-preflight.py --approve-dependency-request REQUEST_ID`. Ready pip/npm bundles are reusable without restarting MCP; `run_with_dependencies` performs offline installation plus explicit commands. Python requires a hash-pinned requirements.lock; npm requires an integrity-pinned registry-only package-lock.json and package.json. Other ecosystem caches and exact runtime versions may require local provisioning.
- Persist a task acceptance checklist with `create_task`, `get_task` and `update_task`. Marking a step passed requires successful job evidence; work does not auto-replay after a restart.
- `run_web_check` starts an app and checks HTTP within the isolated network namespace. Optional browser DOM verification requires a locally installed compatible Chromium. No host port is exposed.
- Locally register an existing workspace or clone a public GitHub repository using local-preflight.py. Publish an explicitly reviewed harness branch to a new private repository using `--publish-new-github PROJECT BRANCH COMMIT_SHA OWNER/REPO` with locally authenticated GitHub CLI. Existing GitHub connector publication and PR workflows are separate.

### Acceptance

From the trusted checkout, after active jobs finish:

```bash
bash deploy.sh &&
~/.local/share/wsl-dev-harness/.venv/bin/python smoke-mcp.py &&
~/.local/share/wsl-dev-harness/.venv/bin/python smoke-universal.py
```

The universal smoke starts a second temporary loopback server, creates a disposable project, writes Python and JS features, tests them, checks HTTP, records task evidence, commits, restarts the temporary server and removes its workspace. It does not modify existing projects. Refresh the ChatGPT plugin schema and verify the 40 remote tools separately. Actual Windows reboot recovery, network package downloads, GitHub repo creation and browser rendering must be verified separately when appropriate.

## v0.6.1 — Approved release deployment

The independent local supervisor queues exact, locally approved SHA256 release bundles, drains active jobs, runs temporary-server integration tests, deploys and probes the user services, and reports rollback or failure. It never approves its own new code or grants arbitrary remote host execution. It records before/after MCP tool catalog digests and whether a client schema refresh is required; it cannot manipulate ChatGPT plugin settings.

Review the release manifest with `python3 deployment-supervisor.py --plan` and the source diff locally. Install the supervisor with `--install` once. For the first upgrade from a legacy server without admission draining, ensure no other sessions are submitting jobs, then use `--approve-and-enqueue REVIEWED_SHA256 --bootstrap-idle-confirmed`. Subsequent approved releases can be queued via `request_deployment` and inspected via `get_deployment_status`. See Setup for details.

## v0.7.0 — Generic runtime and stable capability interface

Use `capability_catalog` and `invoke_capability` (contract version 1) for future capabilities. Legacy MCP tools remain for compatibility; new operations are registered in the explicit typed capability catalog instead of adding MCP tools. `runtime.inventory` reports operator-staged runtime profiles; declarative profiles are not language-specific. Existing Java configuration is translated at the boundary for backward compatibility. `workflow.start`, `workflow.status`, `workflow.list` and `workflow.cancel` implement a persistent bounded command DAG, independent of the chat session while the server stays up. Failed prerequisite steps block dependents; interrupted commands are not automatically replayed. This is not a separate model-driven coding agent. A model provider, agent loop, network-enabled container lifecycle and browser rendering remain separate work.
