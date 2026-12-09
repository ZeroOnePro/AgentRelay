# AgentRelay MCP tools

The AgentRelay MCP endpoint uses Streamable HTTP at `/mcp`.

| Tool | Use |
| --- | --- |
| `chat_projects`, `chat_create` | Find, create or snapshot a privately managed workspace. |
| `chat_workspace`, `chat_checkpoint` | Resume by project name, record the goal, acceptance criteria, evidence and next step. |
| `chat_inspect` | Run read-only inventory and declaration range detection for Go, Python, JavaScript and TypeScript. The result reports which work was reused by content hash, with counts of parsed and reused files. |
| `chat_code_navigation` | Run Go language-server queries for `definition`, `references`, `incoming_calls`, and `outgoing_calls`. Requires `go_navigation_available` in `chat_workspace`. |
| `chat_read`, `chat_write` | Bounded text reads and atomic digest-guarded writes. |
| `chat_patch` | Apply one unified patch across multiple paths inside the project. |
| `chat_run`, `chat_pipeline` | Run one developer-selected command or up to 16 ordered commands. |
| `chat_npm_metadata`, `chat_install_npm` | Retrieve exact public package metadata and install a locked dependency graph in the project. |
| `chat_job`, `chat_jobs`, `chat_cancel` | Read bounded logs and diagnostics, wait for jobs across projects, or cancel one job and reap its process scope. |
| `chat_processes` | Find the queued or running job in one project and check whether its terminal accepts input. |
| `chat_terminal_open`, `chat_terminal_attach` | Start an isolated WSL terminal or resume its output by job ID. Omit `argv` to start Bash. |
| `chat_terminal_input`, `chat_terminal_resize` | Send input or change the size of a ready terminal. Use `chat_cancel` to close the terminal and reap its processes. |

Supply a unique `request_id` per queued operation. Reuse it with identical inputs if the transport disconnects. For builds and tests, use `chat_run` or `chat_pipeline`. Read output from the returned `next_offset`. With `wait_for_output: true` and a positive `limit`, `chat_job` returns as soon as new output is available, the job stops, or the wait expires. Existing calls without `wait_for_output` keep waiting for job completion. Use a log limit of at least four bytes to keep UTF-8 characters intact across pages.

For interactive commands, use `chat_terminal_attach` with `limit: 0` to check or wait for `terminal_ready` before sending input. With a positive limit it returns log output from the requested byte offset, waiting up to 15 seconds for more output or exit. After a disconnect, find the session with `chat_processes` and attach using the same job ID and your last `next_offset`. The terminal lives for the job timeout, which is five minutes by default and up to 15 minutes. Its logs remain available after exit or restart until normal retention removes them. A service restart stops active sessions and records them as interrupted.

Send each distinct terminal input with its own `request_id`. While the terminal is active, retry the full original text with the same ID until the cumulative `bytes_written` reaches its UTF-8 byte length. The server skips bytes it already accepted. Finish any partial input before sending a new input. A zero count means the buffer has accepted no bytes yet. Avoid placing credentials in input because it can appear in terminal output.

Each project admits one queued or running operation. Use distinct isolated projects for parallel work. Use `chat_processes` and `chat_jobs` to track the job scopes. The managed terminal runs under the same local project policy as commands and builds. Native Windows operations and external Git or deployment actions use their existing local approval paths.

For Go navigation, send a workspace-relative `path`, one-based `line` and `column` in UTF-16 code units, and a `mode`. Use the function declaration for call hierarchy and a declaration or usage for references. Locations are workspace-relative. A partial result can reflect excluded files or output limits. Call hierarchy covers static calls. Retrieve the structured JSON from the job log.

Start with `chat_workspace` for known work, then use the latest checkpoint revision and actual job status. For a new task, inspect `AGENTS.md` and related files, run the shortest useful checks, and verify the final Git state and test exit codes. Use `git diff --` with relevant paths to narrow output. A Chat connection may require its own confirmation for write tools depending on client configuration.

Diagnostic summaries identify TAP counts and common Go, Rust/Cargo, pytest, Python unittest and Gradle failure lines. Summaries are bounded hints, not a replacement for the command exit status or test evidence. They do not infer a test pass from absent failure lines.

Optional host tools: `chat_host_operations` lists locally approved operation definitions, `chat_host_request` submits one named operation with a unique request ID and reason, and `chat_host_get` reads the requesting identity's persisted result with optional 0–15 second wait. Approval is performed only in the private dashboard. Reuse the request ID on retry. The wait can continue an active chat; it cannot wake an ended conversation.

A host request may return `running` immediately when the operator has previously granted the exact eligible service-status operation to that connector. Use `chat_host_get` as usual. There is no MCP tool to create or revoke persistent approvals; the private owner dashboard is the only permission management path.

When the local owner enables `release_maintenance`, `chat_host_operations` also lists `relay-release-<commit>` entries for compatible locally staged releases explicitly allowlisted by the local owner. Use the existing request/get tools; each release change needs one-time dashboard approval. `release_running` means an independent worker is operating; the MCP connection can briefly disconnect on restart. Retry the same request ID after reconnect and inspect its durable result. A rollback to a pre-broker version may require local inspection of the private `.host-operations/<id>.release-result` file. Never replay an ambiguous release action.

Workspace status reports `build_runtimes` for explicitly configured Node/Rust/Java distributions. Normal commands and terminals receive read-only distributions; the npm dependency broker also receives Node when configured. Rust is offline by default. Compiler smoke tests do not establish dependency or production deployment readiness.
