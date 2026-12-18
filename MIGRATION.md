# AgentRelay installation and migration

AgentRelay uses a separate WSL user service, workspace registry, port and data directory.

## Install or update

Run the installer from the confirmed WSL checkout. It builds the Go server from the exact Git commit at `HEAD` with locked Go modules, the Linux C compiler and the minimum Go version declared in [go.mod](agentrelay-go/go.mod). A local Go installation can be selected with `AGENTRELAY_GO=/absolute/path/to/go`. Compilation includes the Tree-sitter libraries.

1. Run `bash install-agentrelay.sh --stage`.
2. Create the owner-only `~/.config/agentrelay/config.json` from `agentrelay.config.example.json`. Set the connector credential policy, optional reviewed snapshot sources and npm registry access.
3. Run `bash install-agentrelay.sh --activate`. The installer rejects an update while jobs hold the activation lock. It switches to the selected release, verifies that the local MCP endpoint returns 401 without a credential and enables the service in the WSL user's systemd session.
4. To return to the previous release, run `bash install-agentrelay.sh --rollback`. Rollback requires a previously staged Go release.

After an update, use existing job IDs to follow previous results. For a deliberate new execution, supply a fresh request ID.

After activating a reviewed release with new MCP tools, refresh the ChatGPT app's tool discovery if it still shows the old catalog. Verify that it advertises `chat_processes` and `chat_terminal_attach` before using those tools. Existing open, input, resize and job calls still work through their existing names.

The local dashboard is available at `http://127.0.0.1:8771/dashboard`. Enter a dedicated bearer or a valid AgentRelay OAuth access token. Select a project and a recent job to see its client, execution status, exit code and paginated log.

For a token-free read-only dashboard on a trusted local PC, set `"local_dashboard_port": 8772` in the local configuration and open `http://127.0.0.1:8772/dashboard`. The separate loopback listener serves only the dashboard, and the MCP listener continues to require its configured authentication. Keep the dashboard port out of tunnel and reverse-proxy routes. The setting defaults to `0`, which disables the extra listener.

## Open the dashboard from an iPhone on Tailscale

Set the optional `tailnet_dashboard` configuration to a free `backend_port` on loopback, the exact Serve `https_host` including any nondefault port, and the allowed Tailscale `user_login`. Point a dedicated private HTTPS Tailscale Serve route at that backend. The backend checks the login supplied by Serve. It exposes read-only dashboard routes and optional explicitly enabled operator approval routes. Reserve a separate HTTPS port from existing MCP or Funnel routes.

On iPhone, connect Tailscale using the configured account, open the dashboard HTTPS URL in Safari, and choose **Share → Add to Home Screen → Open as Web App**.

## Enable Go code navigation

Set `go_lsp_executable` to a locally installed `gopls` binary and `go_lsp_toolchain` to the root of its Go distribution. AgentRelay validates both paths and mounts them read-only only during navigation jobs. The bundled declaration index also works without a language server. Go navigation resolves dependencies available in the workspace and Go distribution. External module resolution in navigation jobs is offline, so projects that require third-party modules can use checked-in vendor data. [Go language server](https://go.dev/gopls/)

## Connect ordinary Chat

- Use a dedicated Secure MCP Tunnel for ChatGPT and target `http://127.0.0.1:8771/mcp`. Configure app OAuth for the AgentRelay audience, or use a private tunnel and a dedicated AgentRelay bearer injected by the local tunnel client. Select ChatGPT’s **No authentication** option only for the second setup, where the private tunnel authenticates access and AgentRelay still verifies its upstream bearer. Store both credentials in owner-only files and forward the bearer only to the configured loopback endpoint. The tunnel runtime key authorizes transport. [OpenAI Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
- Claude uses an authenticated HTTPS connector reaching the same endpoint, for example an authenticated MCP route on a fixed Cloudflare Named Tunnel or Tailscale Funnel HTTPS address. Enable OAuth or use the connector's fixed Authorization header field for an AgentRelay bearer. Forward the MCP and protected-resource discovery routes required by the configured method. [Claude custom connectors](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)

Use separate client identities for auditing. The connectors share one configured owner and workspace; a bearer token is never placed in a connector URL.

For an always-on Claude bearer connection, set `auth.public_url` to the approved fixed HTTPS `/mcp` address and use a separate entry in `auth.tokens` for Claude. If migrating from a single `auth.token`, retain its value under a local identity in `auth.tokens` while adding the Claude credential. Run a named tunnel in the same WSL environment as AgentRelay. Route the exact MCP path, preserve its public Host header and use a 404 fallback for other paths. In a locally managed Cloudflare tunnel, the ingress is:

```yaml
ingress:
  - hostname: relay.example.com
    path: ^/mcp$
    service: http://127.0.0.1:8771
  - service: http_status:404
```

An OAuth deployment also routes the protected-resource discovery endpoint. The bearer ingress above keeps the dashboard local. Creating the named tunnel requires a Cloudflare-managed hostname and credentials scoped to that tunnel. [Cloudflare named tunnel](https://developers.cloudflare.com/tunnel/get-started/)

## Offline Go builds

To make a dedicated, canonical local Go distribution available to ordinary command and terminal jobs, explicitly configure `go_build_toolchain` to its GOROOT. It must be separate from workspace and state, locally owned, not a symlink and not group/world writable. The runtime is mounted read-only at `/go-toolchain`; Go auto-toolchain downloads, proxy access and VCS downloads are disabled by default. Dependencies must already be available inside the project (for example via a reviewed vendor directory). This setting does not grant network access or mount the host home or global package cache. Use `AGENTRELAY_E2E_BUILD_GOROOT` in the WSL fixture to test the approved runtime.

## Native operator approval inbox (opt-in)

Configure `host_operations` in the owner-only config with `tailnet_approval: true` and `operations` (map of names to objects with `argv`, `cwd`, and `timeout_seconds`). A valid private `tailnet_dashboard` is mandatory. Use fixed reviewed executables, no chat-controlled arguments or code, and a canonical working directory outside workspace/state. Open the existing private Tailscale web app using the configured owner account. No operator token is entered. The local dashboard remains read-only. The dedicated loopback backend trusts Tailscale Serve and local host processes, and must never be exposed through Funnel or other proxies. Keep the old config and token only while rollback to the previous token-based release is required; the new release ignores the old hash. Approval requests survive restart; interrupted executions are not replayed. Self-upgrades are not implemented in this broker.

For the existing service-status operation only, add `"allow_always": true` to its catalog entry to offer **항상 허용** in the private dashboard. Eligible argv is exactly `/usr/bin/systemctl --user is-active` followed by one or both of `agentrelay.service` and `agentrelay-openai-tunnel.service`. Existing decisions are never converted into grants. The operator must click the new option explicitly. Grants persist privately and are bound to the exact identity and configuration. Revoke through 권한 관리. This does not authorize deployment, self-update, host shell, or arbitrary builds/tests.

### Staged release maintenance

Set `release_maintenance: true` only after installing a compatible release and enabling the private Tailscale approval inbox. The broker recognizes existing owner-staged `~/.local/share/agentrelay/releases/<commit>` directories with exact `commit` markers, canonical private paths, and identical launcher/service definitions. Set `release_candidates` to at most eight exact SHA-1 commit IDs that the local owner has independently reviewed and staged. No unlisted historical release is exposed or accepted, even for rollback. Include the current release if a future rollback to it should remain available. The dashboard distinguishes the previous release from other approved candidates. A user can request and explicitly approve a pinned change. The systemd worker survives the main service restart, uses the existing upgrade/install locks, and records the result in private state. Target config is validated before switching. It checks the actual executable and MCP anonymous rejection after restart; on failure it restores the old link and restarts the old binary. Remote staging, unit changes and rollback to versions without the broker remain local operator procedures. Do not delete recovery records or rollback releases. Never expose the private approval backend through Funnel.

## Run a personal instance for Claude

This lets Claude run commands on the PC as the desktop user without Baton approval. Read "Personal WSL instance" in [PERMISSIONS.md](PERMISSIONS.md) first: anyone holding this bearer controls the account.

1. Either add a `claude-personal` token to the existing owner instance (`~/.config/agentrelay-owner/config.json`, which already serves `chatgpt-tunnel` and `claude-local`) or create a separate owner-only config, for example `~/.config/agentrelay/personal-claude.json`, with `"personal_instance": true`, an existing owner-only `workspace` and its own `state` directory (not the main instance's), `"auth": {"mode": "bearer", "tokens": {"claude-personal": "<at least 32 random bytes>"}, "public_url": "https://<machine>.<tailnet>.ts.net:<port>/mcp"}`, no dashboards, no `host_operations` and no `build_runtimes`.
2. Run it on its own loopback port with `--mcp-only`, for example `agentrelay --config ~/.config/agentrelay/personal-claude.json --port 18772 --mcp-only`, as a separate user service next to the main one.
3. Publish only that port with Funnel on an HTTPS port the main routes do not use (check `tailscale funnel status`): `tailscale funnel --bg --https=<port> http://127.0.0.1:18772`.
4. Check from outside: `curl -i -X POST https://<machine>.<tailnet>.ts.net:<port>/mcp` must answer 401, not 403 or 200.
5. Add it in Claude as a separate custom connector with that URL and the bearer in the Authorization header, the same way as the existing AgentRelay connector. Keep the main AgentRelay connector for isolated development.
