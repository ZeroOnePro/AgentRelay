# Windows host jobs — review-only integration

This change adds a scoped native Windows worker. It does not install or enable the worker automatically, grant arbitrary PowerShell, modify the existing sandbox, or change trusted-main deployment policy.

## MCP contract

- `host.read_page(project, root, path, offset, limit, expected_sha256)`: existing approved host root, bounded 16 MiB UTF-8 or BOM-marked UTF-16 document. Offsets are Unicode character offsets; use the first response's digest on every continuation. A changed document must be reread.
- `windows.job.submit(project, operation, timeout_seconds)`: creates an owned durable job. Read-only operation IDs: disk_usage, task_summary, package_inventory. Fixed package removal IDs: remove_bonjour_print_services, remove_usbipd. No user-supplied commands, paths, arguments, or environment.
- `windows.job.status`, `windows.job.wait` (0–15 seconds), `windows.job.logs`, `windows.job.cancel`: owned job, completion event, exit code and bounded output. Polling must continue while QUEUED/RUNNING. APPROVAL_REQUIRED is a blocker, not success.

## Local enablement (not automatic)

Review the exact source/commit first. Establish a dedicated Windows directory with an NTFS ACL granting only the intended Windows operator, SYSTEM, and Administrators as needed. It must not be beneath Desktop, Downloads, or any general host broker root; no nested junctions or reparse points. Do not put tokens or personal documents there. The WSL process needs access to the directory, and Windows worker must run as the intended **ordinary user**, not an elevated service. Do not start an elevated unattended worker.

Local WSL administrator/operator creates a private mode-0600 `windows-jobs-policy.json` in the actual Harness STATE directory with exactly path (absolute WSL path to the dedicated directory), identity ([st_dev, st_ino] from stat), and projects (explicit allowed project IDs). This is not a remotely exposed configuration action. Reject any overlap with existing broker roots. The service otherwise denies all Windows jobs.

On native Windows, use the reviewed `windows_host_jobs.py` and Python 3.12+ installed in a trusted location: `python windows_host_jobs.py --spool <dedicated directory> serve`. Install a hidden per-user scheduled task only after checking the worker and ACLs locally. Do not use an unreviewed downloaded script or open network service.

The ordinary worker never executes package removal jobs. For an exact queued package removal, the local operator reviews with `review <job_id>`; then from a separately opened elevated Windows console invokes `approve <job_id> <sha256>` and types the complete reviewed digest. Cancellation does not execute the operation. No MCP endpoint approves or elevates a job. The approved local process runs only the fixed package ID using Microsoft App Installer's winget. Verify the package's postcondition locally rather than equating exit zero with removal.

## Constraints and acceptance

- This is a prototype pending native Windows/DrvFS end-to-end, ACL/reparse-point review, process-tree cancellation/timeout review, and service registration. Do not merge to trusted main or deploy as a new host authority before these gates pass.
- Existing Linux sandbox tests mock the native command. They establish queue/ownership/paging/completion/approval-denial semantics, not actual Windows execution.
- No generic PowerShell, arbitrary scheduled task mutation, arbitrary D-drive traversal/delete, or unattended admin approval. Add individually reviewed typed operations instead. Existing scoped file deletion broker remains separate.
- Job retention is deliberately bounded (128 directory entries). The operator reviews terminal records and removes them locally. Interrupted claimed jobs are never silently replayed; inspect them manually. No automatic cleanup or repair of a running job.
- Fixed command outputs can contain local package/task names; authorize project access explicitly. No raw command line or environment disclosure. Output is bounded and paginated; this is not a general log redaction engine.
- Completion event is durable and accessible via polling. Full autonomous workflow DAG integration, native service heartbeat, Windows Job Object process-tree containment, and notification delivery are subsequent gates.
