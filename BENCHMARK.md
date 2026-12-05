# AgentRelay verification and benchmark

## Reproducible WSL checks

The HTTP E2E client executes the project-development steps through the MCP SDK. It starts a temporary bearer-authenticated AgentRelay and uses no model provider, Codex CLI or Claude Code CLI. Install the pinned requirements in a local venv, then run `python -m unittest -v` for source regressions and `python agentrelay_e2e.py` for real MCP. Set `AGENTRELAY_E2E_BROWSER` to an installed Playwright Chromium binary to exercise the real browser.

The WSL fixture checks unauthenticated rejection, read-only policy, source import, parallel workspace admission, npm registry metadata and SHA-512 tarballs, the intended failing Node assertion, a Git patch repair, a successful verification pipeline, Playwright with a real loopback app, preemptive cancellation, a bounded log, an actual Git commit, and context recovery after server restart.

## Measurement boundary

| Metric | Status |
| --- | --- |
| Model processes and API calls in the MCP fixture | 0 required |
| Manually preregistered commands in the MCP fixture | 0 |
| Intentional Node test failure, then successful retry | Exit 1 then exit 0 |
| Fixture dependency installation | Real npm download under registry policy, followed by offline install |
| Real browser | Playwright and locally staged Chromium, inside the offline namespace |
| Successful MCP replies in the WSL fixture | 45 replies and 62,366 UTF-8 bytes in one recorded run, measured from serialized MCP results. Negative transport checks and rejected tool calls are outside this count. |
| Regression tests | 317 passed after incorporating the concurrent host-automation changes in current main |
| Side-by-side local service | Installed in a separate venv. Local MCP rejected anonymous requests and discovered 14 tools with authentication. The existing Harness service and tunnel remained active. |
| Existing deployment | WSL Dev Harness 0.11.30 before the parallel AgentRelay release |
| Comparative ChatGPT, Claude, Codex and Claude Code latency/tokens | Unmeasured |

The HTTP fixture measures executable behavior and transport in WSL. It does not measure either commercial Chat client's tool UI, confirmation policy, model token use or external tunnel latency.

## Chat plan usage

Anthropic documents shared limits across Claude Chat and Claude Code on Pro, Max and Ultra. OpenAI documents a December transition to shared ChatGPT and Codex allowances on Plus, Pro and Business and says Instant chat does not draw on that allowance. The WSL tests do not establish whether a particular exhausted account can still invoke write-capable MCP tools in its available Chat mode. [Anthropic plan usage](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan) · [OpenAI shared allowances](https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits)
