# AgentRelay permissions

| Operation | Read only | Autonomous development | Trusted operations |
| --- | --- | --- | --- |
| Read text, inspect inventory, list managed jobs, read retained output | Allowed | Allowed | Allowed |
| File edits, Git patches, commands, interactive terminals, builds, tests, local commits | Denied | Project namespace | Project namespace |
| npm metadata and lockfile-based install | Denied | Local registry policy | Local registry policy |
| Host file access, system settings, sudo, credentials, unrestricted egress | Denied | Denied | Separate operator authority (outside AgentRelay) |
| Git push, production deploy, host service controls | Denied | Denied | Separate destination-specific authority (outside AgentRelay) |

The connector exposes read-only and autonomous-development profiles. The operator selects read-only projects in the private server configuration. Trusted operations are outside the AgentRelay MCP contract. A Chat tool cannot grant or change operator authority, add a remote destination or expose a workspace host path.

An interactive terminal uses the same offline WSL project boundary as a build. Discovery, reattachment and cancellation are scoped to the selected project's AgentRelay jobs. Windows host operations are outside this service.

New projects have their own managed directory. A local operator can preapprove a source identifier and absolute path for one-way snapshots. Copies omit Git metadata, common secret paths, symlinks, hardlinked files and special files. The writable copy has independent Git metadata and does not modify the original checkout. The operator must review imported content for embedded credentials.

The public npm broker is off by default. When enabled, it reads exact package/version metadata from the public npm registry, or fetches SHA-512 pinned tarballs listed in a package-lock v3. The broker sends fixed HTTPS GET requests to the registry. It does not follow redirects or use project proxy, npm configuration, Git URLs or credentials. npm installs inside the offline workspace with lifecycle scripts disabled for this path. Offline commands can use dependencies already present in the project. Complex automatic resolution and additional online registries require a separate broker.

## Operator approval inbox

Optional host operations are disabled by default. The owner explicitly configures a small catalog of fixed executable/argument vectors and canonical trusted working directories outside managed workspaces and state. MCP clients can request a named operation but cannot supply argv, approve it, change the catalog, or choose another directory. Each request binds the exact operation and requester to a persistent digest. Approvals are available only through the explicitly enabled private Tailscale Serve dashboard, using the exact configured owner login and same-origin POST. The ordinary local and MCP listeners cannot approve. No separate operator token is entered. The dedicated loopback proxy port assumes trusted host processes; never publish it through Funnel or another proxy. Connector tokens cannot authorize approval. By default every host operation requires a decision. The operator can select **Always allow** only when the fixed catalog explicitly marks `allow_always: true` and the server independently recognizes the exact read-only AgentRelay service-status command. The grant is scoped to the exact authenticated connector identity, operation name, arguments, working directory, timeout and configured operator. Changes invalidate it; the private dashboard lists and revokes permissions. Revocation blocks future requests and does not interrupt an already running operation. Host builds/tests, deployment, restarts, credential access and destructive commands cannot use this grant. Sandboxed builds/tests already run without host approval. Do not configure commands that execute chat-writable code, unrestricted interpreters, or self-restarting operations. Self-update/rollback and destination-specific remote Git require separate broker designs.

Optional `release_maintenance: true` exposes only explicitly allowlisted, locally staged AgentRelay releases through the existing host approval catalog. Each request pins current/target revision and target binary SHA-256; only one-time approval is permitted. The independent systemd worker takes the exclusive upgrade lock, verifies the exact executable and anonymous MCP rejection, and restores the old release on a failed switch. No remote fetch, build, arbitrary shell, service-unit changes, or automatic release approval is authorized by this broker. A missing durable result is recovery-required rather than success. The previous version must support this UI/API for results to be visible after rollback; otherwise the private result file remains available locally.

## Direct project development

Use chat_projects and chat_workspace, or chat_create for a new project. Up to 128 workspaces are supported. Run commands with chat_run or chat_pipeline, inspect chat_job output, repair failures and retest. No Baton queue or command registration is involved. Use chat_install_npm for supported lockfiles. Host access and publication retain their separate permissions.

## Project artifacts

Set `artifact_root` to a dedicated absolute directory to enable automatic per-project output directories for current and future writable projects. Each project sees only its own subdirectory. Keep other files and credentials out of this root. Names use ASCII letters, digits, dots, hyphens and underscores. Common build, archive, data, patch and media formats are supported. See artifactLeaf in agentrelay-go/artifacts.go. The most recent 128 eligible files are mounted read-only. A project-specific pattern and directory override this default.

An operator can set `project_artifacts` in the private config to a map keyed by managed project ID. Each entry requires a dedicated absolute `directory` outside state and workspace, and a full-name RE2 `pattern`, e.g. `Demo_Test[0-9]+[.]ipa`. Use a trusted directory supporting hard links. All clients with project execution access can read matching regular single-link artifact files under `/artifacts` (128 maximum). The project file limit rises to 2 GiB, with the existing aggregate workspace quota unchanged. Stream large archives.

For export, create the new file at the project root. Submit a separate chat_run with argv `["agentrelay-export","Demo_Test2.ipa","<lowercase SHA-256>"]`. The service checks the project identity and hash and creates a new file without replacement. No host command runs. Check the job result and verify the next read-only mount before cleaning up your own workspace copy. Existing files cannot be deleted through this interface.

## Personal WSL instance

The default service remains isolated. A separate personal instance runs chat_run, chat_pipeline and interactive terminal jobs as the Linux login user. These commands have the user's filesystem and network access, including access to local credentials, user services and Windows interop when available. Workspace paths set the starting directory only. Job timeouts, cancellation, bounded logs and audit records still apply. Never include secrets in command text or output.

This mode requires exactly one bearer identity (any label, such as `chatgpt-tunnel` or `claude-personal`), its own MCP-only listener, a unique private bearer, and separate owner-only state and work directories. Only that identity's jobs run as the desktop user. Anyone able to use that connector can act as the account owner. Do not share its bearer or connect it to a shared workspace. The local owner must verify the connector audience before activation.

By default the listener is reachable only from loopback, for a local tunnel client. Setting `auth.public_url` is an explicit owner decision to let one remote connector, for example Claude over Tailscale Funnel, run commands as the desktop user. The gateway then accepts only that exact HTTPS Host, admits the proxy's `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host` headers, and still refuses browser requests (`Origin`, `Sec-Fetch-*`), other forwarding headers, non-POST methods and every path but `/mcp`. A leaked bearer then gives remote control of the account: rotate it by replacing the token and restarting the instance. Dashboards, host operations and read-only mounts stay unavailable in personal mode. The profile does not elevate OS privileges or supply passwords. Inspection, navigation and the npm broker keep their isolated execution path.

## Offline build runtimes

Optional `build_runtimes` mounts only locally configured dedicated Node, Rust and JDK distributions read-only at fixed sandbox destinations. Runtime paths cannot overlap managed work, private state or source snapshots; all required executables resolve inside the dedicated distribution. No host home, Cargo credentials, Gradle credentials, or network access is added. Cargo is offline and CARGO_HOME is disposable. Dependency availability is separate from compiler availability; use verified local dependency material, never mount an authenticated host cache.

For Rust, provision a dedicated compiler distribution containing `bin/rustc`, `bin/cargo`, `bin/rustdoc`, compiler shared libraries and the approved `lib/rustlib/<target>` libraries/linker tools. Do not include rustup's entire toolchain tree, documentation, credential helpers or user Cargo home. The restricted-path check reports the rejected relative path; it is not bypassed for installed toolchains.

Use a separate directory for each runtime directly under `~/.local/share/agentrelay/toolchains/`. Set the corresponding `node`, `rust`, or `java` value to its absolute path. Empty entries are disabled. The distribution must be owned by the local user or root, free of hard links and group/world write bits. Only relative symlinks resolving inside the distribution are supported. Keep artifact destinations separate. Personal instances use the host environment and reject these mounts.

To verify, build the relay locally and run `go test -count=1 -v -run '^TestWSLMCP$'` from `agentrelay-go` with `AGENTRELAY_E2E_BINARY` set to the absolute binary path. Set `AGENTRELAY_E2E_NODE`, `AGENTRELAY_E2E_RUST` and `AGENTRELAY_E2E_JAVA` to the reviewed distribution directories for the corresponding compiler and runtime checks. The test uses a disposable workspace and the npm broker for a public locked test dependency.
