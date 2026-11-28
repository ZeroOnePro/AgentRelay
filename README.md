# WSL Dev Harness

ChatGPT → OpenAI Secure MCP Tunnel → WSL MCP server → allowlisted project operations. Designed for personal development on WSL 2/Linux without exposing a public inbound port.

## Quick start

1. Install WSL 2 Ubuntu, Python 3 (with venv), Git and bubblewrap (`sudo apt install python3-venv git bubblewrap`). Verify bubblewrap works on your distribution before granting command execution.
2. Clone this repository into a directory outside the project allowlist: `git clone https://github.com/ZeroOnePro/WSL-Dev-Harness.git ~/workspace/WSL-Dev-Harness`.
3. `cd ~/workspace/WSL-Dev-Harness && bash install.sh` (existing installations: stop server, then `bash upgrade.sh`).
4. Configure explicitly: `python3 configure.py --workspace ~/workspace --project MyProject --exclude MyProject:build --worker-limit 12`. Add `--project` / `--exclude` for each project. Use `--replace` only to deliberately replace an existing configuration.
5. Install OpenAI's official tunnel client (see [Setup](docs/SETUP.md)); create a separate tunnel and runtime key for this PC. Do not commit credentials.
6. Run `~/.local/share/wsl-dev-harness/start-server.sh`, then in a separate terminal `~/.local/share/wsl-dev-harness/start-tunnel.sh`.
7. Register or refresh the ChatGPT MCP plugin using that tunnel; in a new chat invoke `server_info` and `list_projects`. Confirm file and sandbox tools on a disposable test project before real development.

## Capabilities

30 MCP tools: server_info, list_projects, list_files, read_file, write_file, git_inspect, run_command, get_job_status, get_job_logs, cancel_job, delete_file, move_file, inspect_artifact, export_artifact, search_code, apply_changes, run_pipeline, continue_job, list_jobs, read_job_file, apply_job_changes, make_directory, git_commit_branch, run_terminal, terminal_write, terminal_resize, run_batch, wait_jobs, request_docker_build, get_docker_build_status. Weighted worker slots reserve capacity for heavy builds; pipelines retain files across commands and continuations fork a completed snapshot. Batch edits preflight all SHA256 values and attempt guarded rollback on failures (not filesystem-atomic). Guarded text edits require SHA256 or NEW; commands run in disposable snapshots with no network, no host credentials, and no changes propagated to the source. Git inspection is read-only. The startup worker ceiling is calculated from CPU affinity, available memory, disk space, and configuration. Live admission checks can reduce new job concurrency under memory or disk pressure. It is a sizing heuristic, not a per-process resource limit.

## Current limitations

No direct remote-triggered local Git push tool, crash-atomic multi-file transaction, Docker socket access, unrestricted Windows drive access, external dependency network access, or unattended self-update. Local Git commits can be created on a new harness/* branch from explicitly hashed files without touching the original branch or staging index. GitHub connector publishing is separate; the local checkout may require reconciliation. Job metadata and logs survive server restarts; interrupted jobs are not replayed. Successful job output can be copied into source only by explicit guarded file selection. Optional local operator scripts stage JDK/Gradle and register systemd user services; actual runtime provisioning and service startup require a local setup. A local operator may configure a dedicated artifact export folder and explicit read-only input files, including files on a Windows drive. No broad host mounts are allowed. Builds requiring the other capabilities are not yet supported. Snapshot directories and logs are retained locally; monitor and prune state manually after jobs stop. Filename secret filters are not comprehensive; only allowlist projects whose readable contents may be sent to ChatGPT. Do not allowlist the harness installation, config or credential directories. See [security](docs/SECURITY.md).

## Tests

`python3 -m unittest -v` runs the local unit tests. `probe.py` verifies MCP discovery over localhost. Remote integration, concurrency, project builds, and sandbox enforcement must be independently verified on each target PC.

For an existing JDK/Gradle installation, `bash prepare-java-auto.sh BudgeBook` stages the matching runtime locally, without downloads. Run `bash deploy.sh` after configuration changes. For a local Git push, review the commit and use `bash publish-branch.sh PROJECT harness/NAME EXPECTED_COMMIT` locally; credentials never pass to the MCP server.

For multi-step development, follow [AGENTS.md](AGENTS.md): submit independent jobs together with `run_batch`, inspect them with `wait_jobs`, and continue until all requested acceptance criteria are met or a specific blocker requires operator action. `run_terminal` provides isolated PTY-backed input/output and resizing with a bounded lifetime; it is not a full host terminal or a process that survives server restart. `cwd` selects a directory within the snapshot.

Docker builds use a separate local approval workflow: create a request with the Dockerfile SHA256, run `python3 local-docker-build.py REQUEST_ID` locally, review and approve the staged context, and inspect status/logs through MCP. The Docker socket is never passed to a sandbox. `--network=none` limits Dockerfile RUN networking, not registry pulls or remote ADD; enabling RUN networking requires the same explicit local approval. No unattended local Docker execution is enabled.

`bash deploy.sh` now retains the prior release and attempts automatic restoration if the upgrade or readiness probe fails. Run `~/.local/share/wsl-dev-harness/.venv/bin/python smoke-mcp.py` locally after deployment to verify batch, pipeline, continuation and PTY through the actual MCP protocol.
