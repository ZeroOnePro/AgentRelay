# FIFA provisioning candidate v0.2.0

Pinned public MIT upstream: [isideload](https://github.com/nab138/isideload/tree/326e56229d0727cb6e7b34c8cf03e37e2cd3e17d). This module stops before zsign. No proprietary Sideloadly code, app installation, certificate revocation, app ID creation or device registration. Existing FIFA signing team and bundle must match.

## Local build and initial setup

Use a reviewed Rust toolchain (edition 2024) and dependencies: `cargo build --release` from this directory. Rust compile and Apple API must be independently verified; a source commit is not evidence of successful authentication. A locally reviewed Apple CA bundle and trusted HTTPS Anisette v3 endpoint are required. No public endpoint is selected automatically. Anisette backend trust and availability remain deployment prerequisites. Use the same Apple account as the installed FIFA app. Never supply passwords, pairing records or 2FA via MCP, CI, logs, or chat.

## Modes

* Default (offline): `python3 prepare.py --udid "$UDID" --apple-ca "$APPLE_CA"` validates the current cached generation, no provider invocation or network.
* Explicit initial login: add `--login --account "$APPLE_ID" --anisette "$TRUSTED_ANISETTE" --provider target/release/harness-ios-provisioner`. Password and verification code are entered only in the local terminal. New development certificate requires a separate prompt. No certificate deletion.
* Session renewal: replace `--login` with `--renew`. The minimal session data required by isideload's token API is stored in OS keyring, scoped by account, endpoint and team. Renewal never falls back to password or certificate issuance. Both online modes are rate-limited; no automatic retries. Keyring backend must work locally.
* Broker staging: from the installed Harness virtualenv run `stage_harness.py --apple-ca "$APPLE_CA"` locally after reviewing material. It uses the existing registered device and creates a private ios-signing directory only if no material or approval exists. No installation policy created; prior material and policy untouched. The existing local approval is still necessary before signing/installing. No action is scheduled by this module.

Valid generations are published atomically under `~/.local/state/harness-fifa-provisioner/`. Failed renewal retains old generation; cache access re-verifies identity, device, certificate membership, CMS, expiry and key match. No secrets in repository. `python3 -m unittest -v test_verify test_prepare` covers local synthetic crypto and safety cases.

Status: candidate; no real account authentication, CA trust setup, Anisette deployment, end-to-end signing or device install claimed. Never replace a working installed app or revoke certificates without reviewing the exact impact.
