# Architecture

ChatGPT calls a custom MCP plugin over the OpenAI Secure MCP Tunnel. The local tunnel client forwards to Streamable HTTP on 127.0.0.1:8769/mcp. The Python FastMCP service exposes guarded file operations, read-only Git inspection, and an asynchronous job queue. Jobs copy a project snapshot and run with bubblewrap. Job IDs enable polling, bounded log retrieval and cancellation. Local config selects projects, snapshot exclusions and resource policy; tunnel credentials are separate from the MCP process.

The worker pool is calculated once at startup as the minimum of CPU affinity minus reserve, available RAM minus reserve divided by the estimated per-worker memory, available disk divided by snapshot limit, and configured upper bound. It cannot prevent CPU/memory exhaustion and does not dynamically scale during a session. For heavy builds reduce the cap or increase the estimate.

Optional read-only input files are exposed inside jobs at `/inputs/<label>`. Successful jobs can hash and export selected outputs to a locally configured directory, without mounting the destination in the sandbox.

## v0.3.0 development loop

Use `search_code` for bounded literal search, `apply_changes` for SHA256-guarded batches, `run_pipeline` for sequential commands in the same snapshot, `continue_job` to fork an executed job's sandbox, and `list_jobs` for occupancy. The weighted scheduler admits a job only if its requested slots fit the current startup capacity. Weights are scheduling estimates, not CPU or memory enforcement. A failed command stops a pipeline; a completed snapshot may be forked for diagnosis. Changes do not propagate back automatically.

A local operator may stage a JDK and Gradle distribution with `prepare-java.sh`; the sandbox mounts only that prepared runtime and optional read-only `modules-2` dependency cache. Systemd user services are optional. The GitHub connector may publish a separate remote commit, with local checkout reconciliation handled explicitly.
