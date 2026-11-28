# Architecture

ChatGPT calls a custom MCP plugin over the OpenAI Secure MCP Tunnel. The local tunnel client forwards to Streamable HTTP on 127.0.0.1:8769/mcp. The Python FastMCP service exposes guarded file operations, read-only Git inspection, and an asynchronous job queue. Jobs copy a project snapshot and run with bubblewrap. Job IDs enable polling, bounded log retrieval and cancellation. Local config selects projects, snapshot exclusions and resource policy; tunnel credentials are separate from the MCP process.

The worker pool is calculated once at startup as the minimum of CPU affinity minus reserve, available RAM minus reserve divided by the estimated per-worker memory, available disk divided by snapshot limit, and configured upper bound. It cannot prevent CPU/memory exhaustion and does not dynamically scale during a session. For heavy builds reduce the cap or increase the estimate.

Optional read-only input files are exposed inside jobs at `/inputs/<label>`. Successful jobs can hash and export selected outputs to a locally configured directory, without mounting the destination in the sandbox.
