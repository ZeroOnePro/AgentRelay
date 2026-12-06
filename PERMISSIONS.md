# AgentRelay permissions

| Operation | Read only | Autonomous development | Trusted operations |
| --- | --- | --- | --- |
| Read text, inspect inventory, read job evidence | Allowed | Allowed | Allowed |
| File edits, Git patches, commands, builds, tests, local commits | Denied | Project namespace | Project namespace |
| npm metadata and lockfile-based install | Denied | Local registry policy | Local registry policy |
| Host file access, system settings, sudo, credentials, unrestricted egress | Denied | Denied | Existing local operator policy |
| Git push, production deploy, host service controls | Denied | Denied | Existing destination-specific broker and approvals |

The connector exposes read-only and autonomous-development profiles. The operator selects read-only projects in the private server configuration. The trusted tier uses the existing WSL Dev Harness broker, which has its own policy and approval contract. A Chat tool cannot grant or change operator authority, add a remote destination or expose a workspace host path.

New projects have their own managed directory. A local operator can preapprove a source identifier and absolute path for one-way snapshots. Copies omit Git metadata, common secret paths, symlinks, hardlinked files and special files. The writable copy has independent Git metadata and does not modify the original checkout. The operator must review imported content for embedded credentials.

The public npm broker is off by default. When enabled, it reads exact package/version metadata from the public npm registry, or fetches SHA-512 pinned tarballs listed in a package-lock v3. The broker sends fixed HTTPS GET requests to the registry. It does not follow redirects or use project proxy, npm configuration, Git URLs or credentials. npm installs inside the offline workspace with lifecycle scripts disabled for this path. Offline commands can use dependencies already present in the project. Complex automatic resolution and additional online registries require a separate broker.
