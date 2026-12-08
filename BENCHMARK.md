# AgentRelay verification and benchmark

## Reproducible WSL checks

From `agentrelay-go`, run `go build -trimpath -o /tmp/agentrelay-e2e .` and `AGENTRELAY_E2E_BINARY=/tmp/agentrelay-e2e go test -race -count=1 -v ./...`. Set `AGENTRELAY_E2E_BROWSER` to an installed Playwright Chromium binary to exercise the real browser. The Go MCP SDK client runs the fixture against a separate bearer-authenticated AgentRelay process.

The WSL fixture checks unauthenticated rejection, read-only policy, source import, parallel workspace admission, npm registry metadata and SHA-512 tarballs, the intended failing Node assertion, a Git patch repair, a successful verification pipeline, Playwright with a real loopback app, preemptive cancellation, a bounded log, an actual Git commit, and context recovery after server restart.

The Go run on 2026-12-06 also verified Host and Origin checks, a terminal resize and input, an out-of-project hardlink rejection, and AF_VSOCK rejection from within the sandbox. The remaining operations ran after a forced service restart and recovered the checkpoint and synthetic Git commit.

## Claude Chat over temporary HTTPS

Claude's regular chat connected to a Go AgentRelay instance with a disposable workspace and temporary bearer identity. Matching WSL job records confirm these steps.

| Operation | Job ID | Exit |
| --- | --- | --- |
| Install `is-number@7.0.0` | `725e0cb362ac1dc01e7d4c1e2d50e3a9` | 0 |
| Intentional `npm test` failure | `a03e9ac78cf3a9d6371f55415d6bbc39` | 1 |
| Corrective patch | `e0b79cd02e07db478d2f4d871c196f1b` | 0 |
| Passing `npm test` | `b7d1a42f4369d5f39db4cff5f20aed4d` | 0 |
| Git commit | `afcfc937f4da46b12b97a5cd2c3bba86` | 0 |

Claude reported synthetic commit `a0e92062a922afc5fa417d03f2bfbec7b57e5fdf` and checkpoint revision 1. The Claude connector was disconnected, the HTTPS tunnel stopped, and the synthetic workspace removed. The fixed Claude HTTPS route separately returned 401 anonymously, succeeded with authentication and kept the local dashboard outside its exposed routes.

## ChatGPT Chat over Secure MCP Tunnel

In ordinary Chat, the AgentRelay MCP tools installed `is-number@7.0.0` in a new synthetic workspace, observed the intended `npm test` assertion failure, repaired the function and then passed both tests. The workspace recorded a local Git commit and checkpoint revision 1. A later read-only Chat tool call recovered the checkpoint. The local records confirmed the relevant package, test and Git jobs.

## AgentRelay operations verification on 2026-12-07

The installed AgentRelay service and the Secure MCP Tunnel were restarted separately. MCP calls after each restart recovered the original synthetic workspace and its revision 2 checkpoint. Earlier job output was still available. A fresh run against the original clean Git checkout passed both Node tests.

Two independent synthetic workspaces ran concurrently for 26.4 seconds and passed two tests each. The integration copied both files from the second workspace with matching SHA-256 digests and passed all six Node tests. The integration commit left the first workspace clean.

| Check | Observed result |
| --- | --- |
| Windows login startup | The startup task launched after a host reboot and both AgentRelay services became active. The original workspace, checkpoint and job logs were available after boot. |
| Local dashboard | Authenticated Chromium displayed successful jobs and the `log_limit` status while switching between workspaces. Job log bodies are available through `chat_job` and are absent from the dashboard. |
| Job log size and retention | A job that exceeded 512 KiB ended with `log_limit`, with exactly 512 KiB persisted. After 65 jobs, the oldest job and log had been removed and 64 records remained. |
| Workspace storage | A separate loopback instance using the deployed binary blocked a workspace with more than 2 GiB of sparse files and required local review. Removing the fixtures and restarting that instance restored command execution. |

## Standalone integration verification on 2026-12-08

Commit `c6b9396879733a40da6c9a52d2d66293b260edad` passed a real WSL build, `go vet`, and `AGENTRELAY_E2E_BINARY=<built binary> go test -race -count=1 -v ./...` through an approved host action. Overall Go test time was 12.674 seconds (WSL MCP fixture 11.65 seconds). The fixture preserved the production dashboard and terminal-resume changes and passed two independent authenticated MCP identity tests for checkpoint handoff, stale-checkpoint rejection, concurrent compare-and-swap writes, job overlap and same-workspace admission. Terminal reconnect, idempotent input, Ctrl-C, UTF-8 boundaries, cancellation, recovery and local dashboard access boundaries passed. The Tailscale route policy unit tests passed. The physical iPhone, optional real browser and Go LSP checks were not exercised in this run. This is a synthetic MCP integration test, not a fresh live Claude Chat connector session or production deployment. Actual ChatGPT-to-Claude handoff and comparative performance remain open.

## Historical measurement boundary

These figures describe earlier verification, not a fresh run of the standalone source.

| Metric | Status |
| --- | --- |
| Model processes and API calls in the MCP fixture | 0 required |
| Manually preregistered commands in the MCP fixture | 0 |
| Intentional Node test failure, then successful retry | Exit 1 then exit 0 |
| Fixture dependency installation | Real npm download under registry policy, followed by offline install |
| Real browser | Playwright and locally staged Chromium, inside the offline namespace |
| Comparative ChatGPT, Claude, Codex and Claude Code latency/tokens | Unmeasured |

Performance comparisons and model token-use measurements remain open.

## Chat plan usage

Anthropic documents shared limits across Claude Chat and Claude Code on Pro, Max and Ultra. OpenAI documents a December transition to shared ChatGPT and Codex allowances on Plus, Pro and Business and says Instant chat does not draw on that allowance. The WSL tests do not establish whether a particular exhausted account can still invoke write-capable MCP tools in its available Chat mode. [Anthropic plan usage](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan) · [OpenAI shared allowances](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits)
