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
| `chat_job`, `chat_jobs`, `chat_cancel` | Read paged logs and diagnostics, wait for several project operations in one call, or cancel one operation and reap its processes. |
| `chat_terminal_open`, `chat_terminal_input`, `chat_terminal_resize` | Run a project-local interactive terminal and send input or resize it. Read output through `chat_job`. |

Supply a unique `request_id` per operation. Reuse it with identical inputs if the transport disconnects. A returned job ID can be queried after reconnect. Use byte offsets returned by `chat_job` for subsequent log pages. Use a small output limit for routine status checks.

For Go navigation, send a workspace-relative `path`, one-based `line` and `column` in UTF-16 code units, and a `mode`. Use the function declaration for call hierarchy and a declaration or usage for references. Locations are workspace-relative. A partial result can reflect excluded files or output limits. Call hierarchy covers static calls. Retrieve the structured JSON from the job log.

Start with `chat_workspace` for known work, then use the latest checkpoint revision and actual job status. For a new task, inspect `AGENTS.md` and related files, run the shortest useful checks, and verify the final Git state and test exit codes. Use `git diff --` with relevant paths to narrow output. A Chat connection may require its own confirmation for write tools depending on client configuration.

Diagnostic summaries identify TAP counts and common Go, Rust/Cargo, pytest, Python unittest and Gradle failure lines. Summaries are bounded hints, not a replacement for the command exit status or test evidence. They do not infer a test pass from absent failure lines.
