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
