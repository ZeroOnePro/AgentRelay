# AgentRelay installation and migration

AgentRelay uses a separate WSL user service, workspace registry, port and data directory. The optional WSL Dev Harness compatibility service keeps its existing installation path, stored approvals and MCP contract. Existing migrations can keep the legacy service while the workflows that depend on it are retired.

## Install or update

Run the installer from the confirmed WSL checkout. It builds the Go server from the exact Git commit at `HEAD` with locked Go modules, the Linux C compiler and the minimum Go version declared in [go.mod](agentrelay-go/go.mod). A local Go installation can be selected with `AGENTRELAY_GO=/absolute/path/to/go`. Compilation includes the Tree-sitter libraries.

1. Run `bash install-agentrelay.sh --stage`.
2. Create the owner-only `~/.config/agentrelay/config.json` from `agentrelay.config.example.json`. Set the connector credential policy, optional reviewed snapshot sources and npm registry access. Leave the existing Harness config in place.
3. Run `bash install-agentrelay.sh --activate`. The installer rejects an update while jobs hold the activation lock. It switches to the selected release, verifies that the local MCP endpoint returns 401 without a credential and enables the service in the WSL user's systemd session.
4. To return to the previous release, run `bash install-agentrelay.sh --rollback`. The launcher can start the previous pre-Go release when it is still installed. Both versions read the same workspace, checkpoint and job records.

After a runtime change, use existing job IDs to follow previous results. For a deliberate new execution, supply a fresh request ID. A persisted request from the other runtime may use a different input encoding and will be rejected if resubmitted with its old request ID.

The local dashboard is available at `http://127.0.0.1:8771/dashboard`. Enter a dedicated bearer or a valid AgentRelay OAuth access token. Select a project and a recent job to see its client, execution status, exit code and paginated log.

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

## Retire an independent Harness installation

Verify a normal Chat client against AgentRelay before switching. Check for active legacy jobs and confirm where any remaining deployment, host or iOS workflows will run. Disconnect the legacy Chat plugin and disable its service, tunnel and instance-specific timers. Preserve the legacy checkout, workspace state and a private copy of the service definitions and configuration for rollback. A reviewed AgentRelay import creates a separate copy of a source checkout. Restore the saved unit and configuration files before re-enabling a legacy workflow. Production deployment, Git publication, privileged operations and host operations continue under their own authority.
