# FIFA local provisioning candidate

Source reference: isideload (MIT), commit 326e56229d0727cb6e7b34c8cf03e37e2cd3e17d; its public authentication, certificate, device, and App ID APIs. No Sideloadly binary reverse engineering or copied proprietary code.

Purpose: stop immediately before zsign, producing an exact existing FIFA Team/App ID development certificate, its locally generated matching private key, and a validated Apple provisioning profile. No automatic revocation, new app ID, new device registration, credential collection through MCP, signing, or installation. An explicit local trusted HTTPS anisette endpoint and trusted Apple CA bundle are prerequisites, not supplied by this candidate. Apple authentication and 2FA occur in local terminal. No login retry on provider failure. No persistent Apple auth session implemented. The key remains in a private Linux home directory; the anisette state is stored through the OS keyring. Do not share these files or commit them.

Build in a reviewed local Rust environment: `cargo build --release` from this directory, with the pinned upstream source and reviewed dependencies. Run `python3 prepare.py --help` to inspect the local CLI. The generated material is accepted only if its CMS signature, identity, device, certificate membership, expiration, and local key match pass. Validate that the currently installed app uses the same signing identity before any update. Never revoke an existing certificate to make room without separate review.

Status: source candidate; real Apple API, crate compilation, credential storage backend and device signing must be independently tested. No production deployment or signing claim.
