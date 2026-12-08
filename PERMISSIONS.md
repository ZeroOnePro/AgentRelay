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
