"""One-time local enrolment of the exact FIFA LAN update provider."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


class SetupProblem(ValueError):
    """A local diagnostic with no account, device or key data."""


def enroll(args):
    installed = Path.home()/".local/share/wsl-dev-harness"
    sys.path.insert(0, str(installed))
    import server
    if Path(server.__file__).resolve() != (installed/"server.py").resolve():
        raise ValueError("Unexpected Harness module")
    args.stage = "registered FIFA device"
    server.recover_projects()
    registered = server.ios_policy("fifa16")
    if registered["process"] != "fifa":
        raise ValueError("Exact registered FIFA device required")
    args.stage = "trusted signing tools"
    paths = {
        "Windows Python": Path(args.windows_python),
        "zsign": Path("/usr/local/bin/zsign"),
        "Windows LAN worker": server.FIFA_LAN_ROOT/"windows_lan_update.py",
        "Apple signing provider": server.FIFA_LAN_ROOT/"harness-ios-provisioner",
        "Apple CA bundle": server.FIFA_LAN_ROOT/"apple-ca.pem",
        "provisioning script": server.FIFA_LAN_ROOT/"prepare.py",
        "verification script": server.FIFA_LAN_ROOT/"verify.py",
    }
    missing = [label for label, path in paths.items() if not path.is_file()]
    if missing:
        raise SetupProblem("Missing required tools: " + ", ".join(missing))
    tools = server.fifa_lan_tools(args.windows_python)
    args.stage = "local install approval"
    target = server.ios_install_policy_path()
    if target.exists() or target.is_symlink():
        raise ValueError("Existing local approval must be reviewed before changing providers")
    config = {
        "provider": "fifa-lan", "identity": registered["identity"],
        "device_hash": server.digest(registered["udid"].encode()),
        "bundle": server.FIFA_DIAGNOSTIC_BUNDLE, "team": server.FIFA_APPLE_TEAM,
        "windows_python": str(tools["windows_python"]), "host": server.fifa_lan_host(args.host),
        "anisette": args.anisette,
        "tool_hashes": server.ios_install_fingerprint(tools.values()),
    }
    args.stage = "local Apple sign-in and provisioning"
    if input("Prepare signing and enable FIFA16 LAN updates only after device verification? Type ENABLE: ") != "ENABLE":
        return False
    config["account"] = input("Apple ID (local terminal): ").strip()
    if "@" not in config["account"] or len(config["account"]) > 254:
        raise ValueError("Valid Apple ID required")
    try:
        server.fifa_lan_material(registered, config, tools)
        print("Verified cached Apple signing material; no Apple login required.")
    except (OSError, ValueError, subprocess.SubprocessError):
        server.fifa_lan_material(registered, config, tools, "login")
        print("Apple signing material verified and cached.")
    # Signing material is cached separately. An intermittent LAN outage must
    # not force another login. No install policy is published until the exact
    # existing application and paired device have been verified.
    args.stage = "Windows LAN pairing and existing FIFA app"
    with tempfile.TemporaryDirectory(prefix="fifa-lan-enroll-", dir=server.STATE) as work:
        config['host'] = server.fifa_lan_host_call(registered, config, tools, Path(work), lambda stage, data: None, discover=True)
    if server.ios_install_fingerprint(tools.values()) != config["tool_hashes"]:
        raise ValueError("Local tool changed during setup")
    # The exact application identity, paired device, and signing inputs have
    # all been verified. Publish approval atomically without replacement.
    args.stage = "saving local installation approval"
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".fifa-lan-policy-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)
    finally:
        os.unlink(temporary)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Paired iPhone private IPv4 address")
    parser.add_argument("--windows-python", required=True, help="Local WSL path to Windows Python")
    parser.add_argument("--anisette", default="https://127.0.0.1:16969", help="Operator-reviewed HTTPS Anisette v3 endpoint")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Use a local interactive terminal")
    endpoint = urlsplit(args.anisette)
    if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None or endpoint.password is not None or endpoint.query or endpoint.fragment:
        parser.error("Anisette endpoint must be HTTPS without embedded credentials")
    args.stage = "loading the installed Harness"
    os.umask(0o077)
    try:
        if not enroll(args):
            return 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        detail = str(error) if isinstance(error, SetupProblem) else type(error).__name__
        public_reasons = {
            "Locally installed Windows Python required",
            "FIFA tools must be controlled by the local administrator",
            "Existing local approval must be reviewed before changing providers",
            "Windows LAN operation failed or was interrupted",
            "Windows LAN worker has no verified completion receipt",
            "registered_lan_device_unreachable",
            "registered_lan_pair_record_missing",
            "registered_lan_pair_record_unavailable",
            "existing_fifa_app_required",
            "installed_signing_identity_unverified",
            "installed_data_container_unverified",
            "pymobiledevice3_version_mismatch",
            "Valid Apple ID required",
        }
        if str(error) in public_reasons:
            detail = str(error)
        print(f"Setup stopped at {args.stage}. {detail}", file=sys.stderr)
        return 2
    print("FIFA LAN approval recorded. Apple signing inputs and paired app identity verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
