# AgentRelay MCP tools

The AgentRelay MCP endpoint uses Streamable HTTP at `/mcp`. The existing WSL Dev Harness server still publishes its original tools and capability schema.

| Tool | Use |
| --- | --- |
| `chat_projects`, `chat_create` | Find, create or snapshot a privately managed workspace. |
| `chat_workspace`, `chat_checkpoint` | Resume by project name, record the goal, acceptance criteria, evidence and next step. |
| `chat_inspect` | Run read-only inventory and declaration range detection for Go, Python, JavaScript and TypeScript. |
| `chat_read`, `chat_write` | Bounded text reads and atomic digest-guarded writes. |
| `chat_patch` | Apply one unified patch across multiple paths inside the project. |
| `chat_run`, `chat_pipeline` | Run one developer-selected command or up to 16 ordered commands. |
| `chat_npm_metadata`, `chat_install_npm` | Retrieve exact public package metadata and install a locked dependency graph in the project. |
| `chat_job`, `chat_jobs`, `chat_cancel` | Read paged logs and diagnostics, wait for several project operations in one call, or cancel one operation and reap its processes. |
| `chat_terminal_open`, `chat_terminal_input`, `chat_terminal_resize` | Run a project-local interactive terminal and send input or resize it. Read output through `chat_job`. |

Supply a unique `request_id` per operation. Reuse it with identical inputs if the transport disconnects. A returned job ID can be queried after reconnect. Use byte offsets returned by `chat_job` for subsequent log pages. Use a small output limit for routine status checks.

Start with `chat_workspace` for known work, then use the latest checkpoint revision and actual job status. For a new task, inspect `AGENTS.md` and related files, run the shortest useful checks, and verify the final Git state and test exit codes. Use `git diff --` with relevant paths to narrow output. A Chat connection may require its own confirmation for write tools depending on client configuration.
