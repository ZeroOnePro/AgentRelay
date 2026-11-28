# Setup and migration

Official tunnel documentation: https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
Official client: https://github.com/openai/tunnel-client/releases

Install the release asset for your Linux architecture, verify its published SHA256, and place the executable at `~/.local/bin/tunnel-client`. Create a tunnel and least-privilege runtime key in OpenAI Platform. Keep the key local; never paste it into chat or a repository. The start script prompts for it without echoing. Each PC should use its own tunnel. ChatGPT plugin entitlement and tool availability must be verified on the actual account.

Existing installation: allow all jobs to finish, stop the old tunnel if moving to a new PC, and stop only the server process using its recorded PID after inspecting `ps -p PID -o pid,comm` and verifying it is the intended process. Run `bash upgrade.sh` from the new checkout. Backups are retained. Reconfigure projects, run start-server, refresh the MCP plugin, then open a fresh chat. An existing connected tunnel pointing to port 8769 does not need a new key solely for a server restart.

Example project-specific configuration (only use exclusions confirmed to be generated/runtime data):

```
python3 configure.py --project fifa16 --project BudgeBook --project planeat-choice --project AI-Agent-Study --project Harness --exclude fifa16:outputs --exclude fifa16:build --exclude BudgeBook:.budgebook --exclude BudgeBook:build --worker-limit 12
```

Do not use these names on a different computer unless the directories exist. On upgrade from 0.1, the config may not yet exist. Use `--replace` only if intentionally overwriting an existing config.

Troubleshooting: `~/.local/share/wsl-dev-harness/.venv/bin/python ~/.local/share/wsl-dev-harness/probe.py`; inspect `~/.local/state/wsl-dev-harness/server.log`. Tunnel health URL is in `~/.local/share/openai-tunnel/health.url`; `/healthz` and `/readyz` must succeed. Refresh the plugin schema after adding tools. Local HTTP 200 alone does not prove remote tool calls.

## Optional Windows input and output

Create a dedicated directory yourself, for example `/mnt/c/Users/YOUR_USER/Desktop/HarnessOutputs`. Add `--export-directory /mnt/c/Users/YOUR_USER/Desktop/HarnessOutputs` to the configure command. To make one input IPA available in a FIFA16 build, add `--input fifa16:base.ipa:/absolute/path/to/base.ipa`; jobs can read it at `/inputs/base.ipa`. Choose only non-secret inputs. `inspect_artifact` hashes an output of a successful job, and `export_artifact` copies it into the dedicated output directory with an expected SHA256 and no overwrite. This is not a general Windows filesystem mount.

## Java/Gradle offline build profile (v0.3.0)

Find the installed JDK and the exact cached Gradle distribution matching the project's wrapper properties. Run locally: `bash prepare-java.sh PROJECT /absolute/path/to/jdk /absolute/path/to/gradle-VERSION ~/.gradle/caches/modules-2`. Omit the fourth argument if no cache exists. The script stages a copy, validates Java, and preserves other config fields. Restart the MCP server after jobs finish. Use `gradle --offline --no-daemon test` rather than the wrapper, which may attempt a download. If a dependency is absent, provision it locally with your normal trusted build process; the MCP sandbox remains network-disabled. Do not stage credentials. Gradle read-only cache documentation: https://docs.gradle.org/current/userguide/dependency_caching.html.

## Optional auto-start (systemd user services)

After all jobs finish, stop the old manually started server (verify its PID first) and foreground tunnel (Ctrl+C). Run `bash enable-services.sh` locally. Enter the existing tunnel ID and runtime API key locally only. The script writes a protected credential file and enables user services. Inspect `systemctl --user status wsl-dev-harness.service wsl-dev-harness-tunnel.service`, then run the local probe and verify tunnel readiness. Requires a functioning WSL systemd user manager. Windows boot alone does not guarantee WSL launch. Stop both units before an upgrade: `systemctl --user stop wsl-dev-harness-tunnel.service wsl-dev-harness.service`. Restart with `systemctl --user start wsl-dev-harness.service wsl-dev-harness-tunnel.service`. See https://learn.microsoft.com/en-us/windows/wsl/systemd/.

## Upgrade without replacing local configuration

Run `bash deploy.sh` from a trusted updated source checkout. It verifies the local service is reachable and has no queued/running jobs (when the installed version supports `list_jobs`), tests the staged source, stops only the recorded server or its systemd unit, upgrades, restarts, and probes. For v0.2.1, inspect all active jobs before invoking it with `--legacy-idle-confirmed`. No tunnel restart or config rewrite is needed for manual service mode. Do not run during another development session. Review any rollback message before retrying.

## v0.4.0 upgrade and local Git

Run `bash prepare-java-auto.sh BudgeBook` from the repository to locate a preinstalled JDK and the cached Gradle matching the wrapper version. It does not download anything or run a project build. If either runtime is absent, provision it locally first. Then run `bash deploy.sh` once no other sessions are using the server; local configuration is preserved. Refresh ChatGPT's tools. Local Git branch creation uses `git_commit_branch` and leaves the current checkout/index unchanged. Review with `git show harness/NAME`; to push the exact reviewed commit, run `bash publish-branch.sh PROJECT harness/NAME EXPECTED_COMMIT` locally and approve the displayed destination. No force push.

### Readiness gate and Windows login

The tunnel unit must wait for a successful MCP protocol probe, not just systemd `After=` ordering. Without this gate tunnel-client 0.0.21 can start before port 8769 opens, fail its startup catalog, and disable control-plane polling while the process remains active. The generated unit uses `ExecStartPre`, `PartOf=wsl-dev-harness.service`, and automatic restart. Verify both units are active, the tunnel's `/readyz` responds successfully, and an actual remote tool call succeeds. Do not treat process status alone as readiness.

On WSL with systemd enabled, run `sudo loginctl enable-linger "$(id -un)"` locally. Windows Task Scheduler can launch `wsl.exe -d DISTRO -u USER --exec /bin/sleep infinity` at Windows user logon, keeping a WSL session alive without an open terminal. Configure the task under the actual Windows account, with no execution time limit, IgnoreNew for multiple instances, and restart on failure. This is a login-triggered configuration, not a pre-login boot service; verify on the target PC after reboot. See https://learn.microsoft.com/en-us/windows/wsl/systemd/.

## v0.5.0 deployment and Docker build approval

`bash deploy.sh` performs preflight tests, serializes deployment with a lock, backs up the exact installed release, and checks the MCP server and (for managed systemd mode) tunnel readiness. On failure it stops the attempted release and restores the saved files; `ROLLBACK_OK` indicates the old release was restored and probed, not that the upgrade passed. Configuration, state and tunnel credentials are not replaced. Do not run while other sessions submit jobs. Then run `~/.local/share/wsl-dev-harness/.venv/bin/python smoke-mcp.py` from this checkout to exercise actual localhost MCP batch, pipeline, continuation and PTY operations without changing source files. Refresh the ChatGPT plugin after deployment; localhost protocol success does not prove remote MCP integration.

For Docker, request an image build with `request_docker_build` using an explicit project, context, Dockerfile and current Dockerfile SHA256. The request does not execute anything. Run `python3 local-docker-build.py REQUEST_ID` on the trusted local terminal. Review the staged context and its fingerprint; type the displayed approval token to execute it once. The helper selects a local Docker daemon, uses an empty client credential directory, and supplies no host mounts or privileges. The Docker daemon and reviewed build inputs must be trusted. `run_network=false` disables Dockerfile RUN network only; base-image pulls and remote ADD can still use the network. `run_network=true` requires explicit local approval as well. Use `get_docker_build_status` for status and bounded logs. The helper builds an image, not a running container or Compose stack; no arbitrary host command or unattended approval service is provided. A crashed local operator may leave a request marked running; inspect the daemon locally before retrying.

### Post-deployment checks

The readiness probe reports only a concise message for transient connection failures; protocol/schema failures still show a traceback immediately. The deployment scripts request a full diagnostic after exhausting readiness retries. Run `~/.local/share/wsl-dev-harness/.venv/bin/python verify-local-ops.py` locally from this checkout to verify the real MCP Git commit path with a disposable file and branch, checking that the original HEAD and index stay unchanged. The exact test branch is removed after validation. Add `--docker` only when ready to approve a tiny `FROM scratch` image build interactively; it does not require registry pulls or RUN networking. The uniquely tagged test image is retained locally. The helper does not change existing project files or install dependencies. A local protocol check does not establish that all new tool schemas are visible to ChatGPT.

### Docker Buildx prerequisite

The local build helper requires a system-wide Buildx CLI plugin; its intentionally empty Docker client configuration does not inherit user Docker plugins or credentials. On Ubuntu 24.04 with Ubuntu's `docker.io`, install `docker-buildx` using APT. For Docker CE use its matching `docker-buildx-plugin` package. The helper checks `docker buildx version` with the same isolated HOME/config as the build, before asking for approval. It does not downgrade to the legacy builder or install packages automatically. Expected preflight failures and failed image builds are reported without nested MCP tracebacks.

The Docker preflight also checks the selected local daemon's server version before requesting approval. To read a previous build without rerunning it, use `python3 verify-local-ops.py --docker-status REQUEST_ID` from the trusted local checkout. This reads only the specified request record and its bounded log. If the original log is empty, the recorded exit code is still useful. No daemon socket is exposed to MCP sandbox commands.

For the fixed synthetic Docker smoke only, the local operator can explicitly consent in the invocation with `python3 verify-local-ops.py --docker --approve-smoke` (use the installed harness venv Python for MCP). The callback verifies the exact two fixed file contents, their fingerprint, regular-file metadata, and disabled RUN networking; any other context is rejected. Arbitrary project builds still require interactive approval. Cancellation is reported separately from a Docker execution failure.

### v0.5.1 local preparation and acceptance

Run all local commands from the trusted source checkout, not through a sandbox. `python3 local-preflight.py --check` checks the user services, protocol discovery, tunnel readiness and system tools without making changes. It does not grant the remote agent host access. The installed server must be upgraded using `bash deploy.sh` while idle to activate v0.5.1.

- `--install-system` explicitly installs a fixed Ubuntu APT package set (nodejs, npm, lua5.1, python3-venv, python3-pip). The distro Node version may not satisfy every project; check its required version separately. No remote tool may initiate APT.
- `--register-input PROJECT LABEL ABSOLUTE_FILE SHA256` preserves existing config and pins the selected input's hash. The server checks that hash for each new job and mounts it read-only. Existing unpinned inputs are backward-compatible. Select the correct verified base IPA, rather than automatically discovering or choosing personal files.
- `--wheelhouse REVIEWED_LOCK NEW_ZIP` downloads binary wheels for system Python from PyPI, with no project scripts, host credentials, direct URLs, index overrides or unpinned requirements. Each noncomment line must be `name==version --hash=sha256:...` with all transitive dependencies pinned. Network fetch requires explicit local invocation. Register the resulting archive as an input using its printed SHA256. In a disposable job, extract it into /tmp and install with `python3 -m pip install --no-index --find-links /tmp/wheelhouse/wheels --require-hashes --target /tmp/python-deps -r /tmp/wheelhouse/requirements.lock`; then set PYTHONPATH=/tmp/python-deps for the test command. Use only the locally generated and hash-verified archive. This is not general npm/Gradle dependency downloading.
- For false-positive credential-named Java source files, `--approve-java-source PROJECT REVIEWED_RELATIVE_PATH SHA256` requires explicit local review that the file contains source code rather than actual credentials. Only exact hash-pinned Java source filenames ending in Credentials.java under src/main/java or src/test/java can be copied into a sandbox. Other denied paths, symlinks and key files remain denied, and direct MCP file tools and Docker contexts do not acquire this exception. Changed or absent approved bytes fail closed. The operator must verify contents locally; never paste real credentials into the chat.
- `--boot-record` records a healthy baseline and, where available, Windows OS boot timestamp and the state of the exact scheduled task. After a real reboot/logon, `--boot-verify` checks that WSL boot ID changed and local service/tunnel readiness recovered, and reports whether Windows boot timestamp changed. Same-boot checks do not count as reboot acceptance. Actual remote discovery is separate.

The host configuration and dependency fetch helpers are local-only, deliberately not remotely executable. An installed-server protocol probe listing 30 tools is not proof that ChatGPT has refreshed its remote plugin schema.

## v0.6.0 managed workspaces and dependency approvals

After deployment refresh the plugin and verify 40 tools, then use create_project for new work. A new workspace has a clean initial Git commit and its registration survives server restarts. An existing directory can only be added by the local operator using `python3 local-preflight.py --register-existing PROJECT`; configuration changes require reload. For a public GitHub repo use `--clone-github OWNER/REPO NEW_PROJECT`. For private clones, use the normal authenticated local Git workflow, then register explicitly. To publish a reviewed harness branch into a **new private** GitHub repo, authenticate gh locally, review the commit, and use `--publish-new-github PROJECT harness/BRANCH COMMIT_SHA OWNER/REPO`. The CLI will not force-push or delete a newly created repo if publication fails. PR creation for existing repositories can use the connected GitHub service.

Project profile detects multiple manifests in the selected directory. It does not install runtimes or infer arbitrary project commands. For a missing generic toolchain use local-preflight.py --install-toolchain with one of its supported language profiles; distro package versions are not guaranteed to satisfy project version requirements.

For pip, create a complete hash-pinned requirements.lock; for npm, use package.json and package-lock.json with integrity-pinned registry entries, no git/file/workspace dependencies. Request a bundle via request_dependency_bundle, review exact hashes with `python3 local-preflight.py --dependency-request-status REQUEST_ID`, then explicitly approve using `python3 local-preflight.py --approve-dependency-request REQUEST_ID`. The status returns a ready bundle_label, usable immediately via run_with_dependencies without restarting. Reuse is based on exact manifest hashes. Local download still needs network and operator consent; actual pip/npm package compatibility is not guaranteed. Native npm lifecycle scripts are disabled during preparation and offline install; projects requiring such scripts need explicit isolated commands after review. Unsupported package managers use explicit offline provisioning.

For full temporary-server acceptance, use the installed venv Python with smoke-universal.py following deployment. Browser mode requires a compatible system Chromium executable with its own sandbox intact; without it HTTP verification is supported but DOM/browser verification is not claimed.

## v0.6.1 independent deployment supervisor

Run from a trusted checkout. Review the source diff and the exact release manifest (`python3 deployment-supervisor.py --plan`). Use `python3 deployment-supervisor.py --install` once to install a fixed local supervisor and systemd user service/timer. This does not approve code. The supervisor is outside the remotely writable project; updating it requires explicit local review.

Approve the exact reviewed release with `python3 deployment-supervisor.py --approve-and-enqueue RELEASE_ID`. For an initial deployment from a legacy server without admission draining, add `--bootstrap-idle-confirmed` only after ensuring no concurrent work is submitted. To approve without queueing, use `--approve-only RELEASE_ID`, then use the MCP request_deployment tool. The timer processes approved requests; the local status command is `python3 deployment-supervisor.py --status RELEASE_ID`. Do not submit another release while recovery is in progress. A failed or interrupted deployment with uncertain recovery retains its drain marker; inspect the recorded status, deploy-logs and user service journal locally before deciding to resume admission.

The supervisor records server-side catalog changes. ChatGPT client refresh is a separate operation: use the plugin's refresh control when necessary and verify actual remote tool availability in a new session. An unchanged catalog normally does not require schema refresh. Server-side readiness is not proof of remote discovery.

## v0.7.0 generic runtime and trial workflow

To stage a new toolchain, locally prepare a reviewed installation directory under ~/.local/share/wsl-dev-harness-runtime/PROJECT/PROFILE (no credentials). Register its JSON declaration using `python3 local-preflight.py --register-runtime-profile PROJECT PROFILE ABSOLUTE_PROFILE_JSON`, e.g. {"bins":["bin"],"executables":["my-tool"],"env":{"MY_HOME":"/toolchains/PROFILE"}}. Paths are fixed to the dedicated staging area; local registration is project-identity-bound and loaded without server restart. The runtime does not download arbitrary executables or accept arbitrary host mounts. The legacy java_runtime configuration remains compatible. A local exact-byte approval for false-positive source filenames is available via --approve-source PROJECT RELATIVE_PATH SHA256; private-key files, denied directories and other non-source data remain excluded. Review locally before granting access.

After deployment and one client schema refresh, call capability_catalog for the stable contract. Run a DAG with invoke_capability(name="workflow.start", arguments={"project":"PROJECT","goal":"Baseline checks","steps":[{"id":"A","commands":[["python3","-V"]]},{"id":"B","commands":[["git","--version"]]},{"id":"C","depends_on":["A","B"],"commands":[["python3","-c","print('PASS')"]]}]}). Each step has its own disposable snapshot; use a single pipeline if generated files must carry across commands. A client disconnect does not stop the workflow; a server restart retains evidence and marks incomplete workflows interrupted. No automatic model-driven debugging or replay is implemented.

See docs/EXPERIMENTS.md for safe trials using existing projects.
