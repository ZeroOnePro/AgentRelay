# AgentRelay architecture

## Decision

ChatGPT or Claude Chat plans, calls tools, interprets test evidence and decides what to edit next. AgentRelay runs local, deterministic operations and persists the results. It makes zero model calls.

```text
ChatGPT via Secure MCP Tunnel    Claude Chat via authenticated HTTPS
                    \           /
                     AgentRelay MCP
                    /       |       \
          private workspace |      read-only dashboard
               bwrap + cgroup       audit and job records
                         scoped npm registry broker
```

One owner can use both connectors against the same Go MCP endpoint, project registry and checkpoint. The worker pool defaults to two to four concurrent jobs, depending on the host's CPU count. The local `workers` setting supports one to eight. The admission cap is twice the worker count. A project admits one queued or running operation at a time. Operations continue after an MCP client disconnects. After a service crash, the next server stops any old operation scope and records interruption. Request IDs identify retries inside each project's retained history.

The gateway provides SHA-guarded text edits, Git patches, project-scoped command arguments, ordered pipelines, interactive PTYs and an isolated Playwright runtime when Chromium is configured. Go AST and Tree-sitter extract declaration ranges for Go, Python, JavaScript and TypeScript. The declaration index reuses unchanged files by content digest and removes entries for paths no longer in the inventory. An opt-in Go language server provides definitions, references and static call hierarchy from the same read-only project view. Other languages can use project-local text search. Job results carry exit code, wall time, 512 KiB of paged logs per job and detected TAP counts, common Go, Rust, Python and Gradle failure lines, and source diagnostics. Checkpoints use revision checks.

## Reference review

| Source | Decision |
| --- | --- |
| [ch0udry fork](https://github.com/ch0udry/chatgpt-local-coder) | The public repository presents a Chat-driven MCP developer server with file and Git operations. AgentRelay requires a dedicated credential in the HTTP header and isolates each workspace. |
| [hoangcoderr server factory](https://github.com/hoangcoderr/chatgpt-local-coder/blob/main/src/server-factory.ts) | Direct registration of filesystem, shell and Git tools, slim discovery and structured results. |
| [Ooonana server factory](https://github.com/Ooonana/chatgpt-local-coder/blob/main/src/server-factory.ts) | Scoped session defaults, result size limits, audit instrumentation and context checkpoints. |
| [localmcpcoder server](https://github.com/JuanseGZZ/localmcpcoder/blob/main/server.js) | Tool-only Chat execution and bearer-protected Streamable HTTP. Its process launch uses a host shell with a chosen working directory. AgentRelay uses a kernel-enforced workspace mount and isolated network namespace. |
| [OpenAI Codex sandbox types](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/sandboxing.rs) | Separate approval and sandbox policy. The Chat endpoint runs no Codex process. |
| [Claude Code repository](https://github.com/anthropics/claude-code) and [Agent Remote Control](https://github.com/whzxc/agent-remote-control) | Terminal workflow and remote-session references. |

AgentRelay uses the official Go MCP SDK at a pinned version and the existing WSL kernel, systemd and bubblewrap stack. The npm broker fetches approved SHA-512-pinned archives from the public registry. Development processes use an offline workspace with a private network namespace.

## Phase status

| Phase | Status |
| --- | --- |
| 0. Inventory | Public source review completed where accessible. Comparative performance baseline pending. |
| 1. Permissions and execution | Private persistent workspaces, namespace, seccomp, cgroups, npm, Git, read-only policy, interactive PTY with reconnect and retry-safe input, cross-project concurrency and cancellation are available in Go. |
| 2. Development and recovery | Durable jobs, idempotent requests, restart recovery and checkpoint implemented. Separate acceptance-criteria records with automatic evidence linkage are not implemented. |
| 3. Verification | Pipelines, multi-file patches, bounded logs and TAP/diagnostic summaries implemented. Common Go, Rust, Python and Gradle failure-line detection is implemented; additional structured test adapters and response compression are pending. |
| 4. Code intelligence | Content-hash declaration indexing for Go, Python, JavaScript and TypeScript. Go LSP provides semantic navigation and static call hierarchy. |
| 5. Platforms | Shared authenticated HTTP endpoint implemented. Ordinary ChatGPT completed the synthetic development loop over Secure MCP Tunnel. Ordinary Claude completed the same class of loop over temporary authenticated HTTPS. Separate authenticated MCP identities passed shared-checkpoint, guarded concurrent-write and admission tests on WSL; actual ChatGPT-to-Claude handoff remains unverified. |
| 6. Product and packaging | New display name, read-only dashboard, side-by-side installer, rollback, and configuration example implemented. Standalone Go packaging. |
| 7. Release | See [benchmark and results](BENCHMARK.md) and [migration](MIGRATION.md) for verification boundaries. |
