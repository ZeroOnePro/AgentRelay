# AgentRelay

AgentRelay lets ChatGPT and Claude Chat operate a private WSL development workspace via authenticated MCP. Chat plans and edits; AgentRelay runs deterministic project-scoped commands, builds, tests and interactive terminals. No model CLI or model API is required.

- [Architecture](ARCHITECTURE.md)
- [Install, update and rollback](MIGRATION.md)
- [MCP tool reference](MCP_TOOLS.md)
- [Permissions](PERMISSIONS.md) and [security](SECURITY.md)
- [Verification and benchmark](BENCHMARK.md)

The Go service is the only runtime. It maintains private workspaces, job records and checkpoints independently. Source snapshots require local approval. Jobs are offline; public npm access is restricted to the optional locked registry broker. Local Git commits are supported; remote Git and production deployment are not part of the current MCP contract.

## Build and test

On Linux with Go 1.25 or later, a C compiler and the required sandbox prerequisites:

```sh
cd agentrelay-go
go build -mod=readonly ./...
go vet ./...
go test -race -count=1 ./...
````

The WSL integration fixture requires a built executable and the local sandbox prerequisites; see BENCHMARK.md. A skipped integration fixture is not evidence of runtime acceptance.
