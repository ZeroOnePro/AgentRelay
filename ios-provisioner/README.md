# FIFA provisioning candidate v0.2.0

Pinned public MIT upstream: [isideload](https://github.com/nab138/isideload/tree/326e56229d0727cb6e7b34c8cf03e37e2cd3e17d). This module stops before zsign. No proprietary Sideloadly code, app installation, certificate revocation, app ID creation or device registration. Existing FIFA signing team and bundle must match.

## Local build and initial setup

Use a reviewed Rust toolchain (edition 2024) and dependencies: `cargo build --release` from this directory. Rust compile and Apple API must be independently verified; a source commit is not evidence of successful authentication. A locally reviewed Apple CA bundle and trusted HTTPS Anisette v3 endpoint are required. No public endpoint is selected automatically. Anisette backend trust and availability remain deployment prerequisites. Use the same Apple account as the installed FIFA app. Never supply passwords, pairing records or 2FA via MCP, CI, logs, or chat.

## Modes

* Default (offline): `python3 prepare.py --udid "$UDID" --apple-ca "$APPLE_CA"` validates the current cached generation, no provider invocation or network.
* Explicit initial login: add `--login --account "$APPLE_ID" --anisette "$TRUSTED_ANISETTE" --provider target/release/harness-ios-provisioner`. Password and verification code are entered only in the local terminal. New development certificate requires a separate prompt. No certificate deletion.
* Session renewal: replace `--login` with `--renew`. The minimal session data required by isideload's token API is stored in OS keyring, scoped by account, endpoint and team. Renewal never falls back to password or certificate issuance. Interactive login has no locally imposed fixed cooldown or daily quota; it requires a local TTY and exclusive lock. Background renewal retains a local anti-loop guard. Apple may reject or lock accounts; HTTP 429 stops without automatic retries, and the pinned client does not expose Retry-After to this wrapper. Do not retry a server rejection until the server permits it. Keyring backend must work locally.
* Broker staging: from the installed Harness virtualenv run `stage_harness.py --apple-ca "$APPLE_CA"` locally after reviewing material. It uses the existing registered device and creates a private ios-signing directory only if no material or approval exists. No installation policy created; prior material and policy untouched. The existing local approval is still necessary before signing/installing. No action is scheduled by this module.

Valid generations are published atomically under `~/.local/state/harness-fifa-provisioner/`. Failed renewal retains old generation; cache access re-verifies identity, device, certificate membership, CMS, expiry and key match. No secrets in repository. `python3 -m unittest -v test_verify test_prepare` covers local synthetic crypto and safety cases.

Status: candidate; no real account authentication, CA trust setup, Anisette deployment, end-to-end signing or device install claimed. Never replace a working installed app or revoke certificates without reviewing the exact impact.


## Integrated FIFA LAN update

The Windows worker targets the registered FIFA app over a paired private IPv4 connection. It requires pymobiledevice3 11.66.1 on Windows. It uses its explicit mobdev2 host and device selection, verifies the installed application-identifier and data container, writes the signed archive in bounded AFC chunks, and sends only an Upgrade command after matching the SHA-256. Success requires the device's upgrade acknowledgement and a fresh lookup showing the expected app version and the previous data container.

A local operator installs the reviewed provider files using **bash install_lan_tools.sh**, then runs **python3 /usr/local/libexec/wsl-dev-harness/fifa-lan/setup_lan.py** with the approved HTTPS Anisette URL, Windows Python's WSL path and the paired iPhone's private IPv4 address. The installation bootstraps the published Apple PKI roots and checks their pinned SHA-256 fingerprints. A reviewed CA bundle can be supplied as a local override. The setup verifies the existing app identity over LAN before presenting Apple prompts. It validates the signing material and publishes the scoped approval itself. The account password and any verification code are entered using the local provider's hidden prompts. A valid cached profile gets reused. An expired profile allows a bounded session-only renewal. Unavailable local keyring, missing existing App ID, device registration, and certificate quota failures are surfaced without revoking certificates.

For a final validated exact artifact under HarnessOutputs, use **device.ios.install.lan_readiness**, then **device.ios.install.lan_start** with the project, relative IPA path and SHA-256. The legacy **device.ios.install.start** also selects the LAN provider when it is locally enrolled. **device.ios.install.status** returns the durable request and the actual byte count or device-reported install percentage. The Windows progress window shows the request and terminal status. Repeated requests for the same app/device/input hash return its existing record. An interrupted operation requires verification of the installed app before further action.
