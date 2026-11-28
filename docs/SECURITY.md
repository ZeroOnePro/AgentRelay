# Security model

- The MCP HTTP server binds to 127.0.0.1; the official tunnel provides transport. Local users/processes may still access the endpoint. Only run on a trusted personal machine.
- Only explicitly named direct subdirectories of the configured workspace are allowed. Known credential paths, symlinks, and hardlinked files are rejected or excluded. This is not a complete secret scanner or a defense against concurrent hostile local filesystem mutation.
- Original project edits are separate guarded text operations. SHA256 reduces accidental overwrite risk but cannot guarantee protection from all concurrent external changes. Delete is a single file operation, move is non-overwriting; neither is recursive. No Git push or commit tools.
- Arbitrary argv execution is isolated using bubblewrap with no network, no host home, no Docker socket or Windows mounts. If bubblewrap fails, do not disable isolation or fall back to host execution. No per-job CPU/RAM enforcement yet; untrusted code can exhaust resources. The queue, timeouts and log limits are best-effort bounds. Keep the allowlist minimal.
- No credentials in repository, command output, audit logs or MCP parameters. Data from allowlisted files can be sent to ChatGPT. Audit logs record actions and paths, not a full tamper-proof record. Backups, snapshots, and logs remain local and require lifecycle management.
