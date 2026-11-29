"""Windows worker for the registered FIFA app over an existing LAN trust relationship."""
import asyncio
import contextlib
import hashlib
import importlib.metadata
import ipaddress
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import stat
import sys
import time
import uuid
import zipfile

BUNDLE = "store.ipa.ios.fifaworld.5Y369ZA474"
TEAM = "5Y369ZA474"
APP_ID = TEAM + "." + BUNDLE
CLIENT_VERSION = "11.66.1"
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
STAGING = "/PublicStaging/pymobiledevice3"
APP_INFO = "Payload/fifa.app/Info.plist"
PROFILE = "Payload/fifa.app/embedded.mobileprovision"


class UpdateStopped(ValueError):
    """A fixed public status reason without input data or device identifiers."""


def validate_request(request):
    common = {"action", "host", "udid"}
    extra = {"ipa", "sha256"} if request.get("action") == "upgrade" else set()
    if request.get("action") not in {"inspect", "discover", "upgrade"} or set(request) != common | extra:
        raise UpdateStopped("invalid_request")
    try:
        address = ipaddress.IPv4Address(request["host"])
    except (ValueError, TypeError):
        raise UpdateStopped("invalid_lan_address") from None
    if not any(address in network for network in PRIVATE_NETWORKS):
        raise UpdateStopped("invalid_lan_address")
    if not isinstance(request["udid"], str) or not re.fullmatch(r"(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16})", request["udid"]):
        raise UpdateStopped("invalid_device_registration")
    if extra and (not isinstance(request["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", request["sha256"]) or
                  not isinstance(request["ipa"], str) or not Path(request["ipa"]).is_absolute() or Path(request["ipa"]).name != "signed.ipa"):
        raise UpdateStopped("invalid_signed_ipa")


def app_identity(app):
    if not isinstance(app, dict) or app.get("CFBundleIdentifier") != BUNDLE:
        raise UpdateStopped("existing_fifa_app_required")
    entitlements = app.get("Entitlements", {})
    if not isinstance(entitlements, dict):
        raise UpdateStopped("installed_signing_identity_unavailable")
    candidates = [v for v in (app.get("ApplicationIdentifier"), entitlements.get("application-identifier")) if v]
    team_ids = [v for v in (app.get("TeamIdentifier"), entitlements.get("com.apple.developer.team-identifier")) if v]
    if not candidates or any(v != APP_ID for v in candidates) or any(v not in (TEAM, [TEAM]) for v in team_ids):
        raise UpdateStopped("installed_signing_identity_unverified")
    container = app.get("Container")
    if not isinstance(container, str) or not re.fullmatch(r"/(?:private/)?var/mobile/Containers/Data/Application/[0-9A-Fa-f-]{36}/?", container):
        raise UpdateStopped("installed_data_container_unverified")
    return container.removeprefix("/private").rstrip("/")


def archive_info(ipa):
    with zipfile.ZipFile(ipa) as archive:
        roots = [name for name in archive.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)]
        if roots != [APP_INFO] or archive.namelist().count(PROFILE) != 1 or archive.getinfo(APP_INFO).file_size > 1_000_000:
            raise UpdateStopped("invalid_signed_ipa")
        info = plistlib.loads(archive.read(APP_INFO))
        version = info.get("CFBundleVersion")
        if info.get("CFBundleExecutable") != "fifa" or info.get("CFBundleIdentifier") != BUNDLE or not isinstance(version, str) or not version:
            raise UpdateStopped("invalid_signed_ipa_identity")
        return version, info.get("CFBundleShortVersionString")


def emit(stage, **details):
    print(json.dumps({"stage": stage, **details}, separators=(",", ":")), flush=True)


async def lookup(install, lockdown):
    async with install(lockdown) as proxy:
        result = await proxy.lookup({
            "BundleIDs": [BUNDLE],
            "ApplicationType": "User",
            "ReturnAttributes": ["CFBundleIdentifier", "CFBundleVersion",
                                 "CFBundleShortVersionString", "Container",
                                 "ApplicationIdentifier", "Entitlements", "TeamIdentifier"],
        })
    app = result.get(BUNDLE) if isinstance(result, dict) else None
    return app, app_identity(app)


async def stream_upgrade(lockdown, install, afc_type, source, size, expected_hash, progress):
    # Use the same transport as the pinned SDK's upgrade API while keeping a
    # bounded buffer for large IPAs and reporting acknowledged AFC byte counts.
    remote = f"{STAGING}/harness-{uuid.uuid4().hex}.ipa"
    checksum = hashlib.sha256()
    sent = 0
    last_report = 0.0
    progress("TRANSFERRING", bytes_sent=0, total_bytes=size)
    async with afc_type(lockdown) as afc:
        await afc.makedirs(STAGING)
        try:
            handle = await afc.fopen(remote, "w")
            try:
                while block := source.read(1024 * 1024):
                    await afc.fwrite(handle, block)
                    checksum.update(block)
                    sent += len(block)
                    now = time.monotonic()
                    if now - last_report >= .5 or sent == size:
                        progress("TRANSFERRING", bytes_sent=sent, total_bytes=size)
                        last_report = now
            finally:
                await afc.fclose(handle)
            if sent != size or checksum.hexdigest() != expected_hash:
                raise UpdateStopped("transferred_bytes_hash_mismatch")
            progress("INSTALLING")
            def status(percent, *unused):
                if type(percent) in (int, float) and 0 <= percent <= 100:
                    progress("INSTALLING", percent=percent)
            async with install(lockdown) as proxy:
                await proxy.send_package("Upgrade", {}, status, remote)
        finally:
            # Remove only the AFC staging path allocated for this request.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(afc.rm_single(remote, force=True), timeout=10)


def verify_update(app, container, original_container, expected):
    if container != original_container:
        raise UpdateStopped("data_container_identity_changed")
    if (app.get("CFBundleVersion"), app.get("CFBundleShortVersionString")) != expected:
        raise UpdateStopped("installed_version_unverified")


async def require_registered_pair_record(request, known_records):
    # Match the pinned SDK lookup, without returning or logging any record data.
    try:
        records = await asyncio.wait_for(known_records(request["udid"], None), timeout=5)
    except (OSError, TimeoutError):
        raise UpdateStopped("registered_lan_pair_record_unavailable") from None
    if not records:
        raise UpdateStopped("registered_lan_pair_record_missing")


async def find_registered_endpoint(request, connect, browse, network_errors):
    """Read-only local enrollment probe: no subnet scan, no new pairing."""
    try:
        client = await asyncio.wait_for(connect(hostname=request["host"], udid=request["udid"]), timeout=8)
    except network_errors:
        pass
    else:
        if client.paired and client.udid == request["udid"]:
            return request["host"], client
        await client.close()
    async with contextlib.aclosing(browse(udid=request["udid"], only_paired=True, timeout=8)) as candidates:
        try:
            async with asyncio.timeout(20):
                async for address, client in candidates:
                    try:
                        ip = ipaddress.IPv4Address(address)
                        valid = any(ip in network for network in PRIVATE_NETWORKS)
                    except ValueError:
                        valid = False
                    if valid and client.paired and client.udid == request["udid"]:
                        return str(ip), client
                    await client.close()
        except TimeoutError:
            pass
    raise UpdateStopped("registered_lan_device_unreachable")


async def execute(request):
    validate_request(request)
    if importlib.metadata.version("pymobiledevice3") != CLIENT_VERSION:
        raise UpdateStopped("pymobiledevice3_version_mismatch")
    from pymobiledevice3.lockdown import create_using_mobdev2, get_mobdev2_lockdowns, _known_lockdown_pair_records
    from pymobiledevice3.exceptions import NoDeviceConnectedError, NotPairedError, DeviceNotFoundError
    from pymobiledevice3.services.afc import AfcService
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    emit("CHECKING_DEVICE")
    if request["action"] == "discover":
        await require_registered_pair_record(request, _known_lockdown_pair_records)
        host, client = await find_registered_endpoint(request, create_using_mobdev2, get_mobdev2_lockdowns,
            (OSError, TimeoutError, NoDeviceConnectedError, NotPairedError, DeviceNotFoundError))
        async with client:
            await asyncio.wait_for(lookup(InstallationProxyService, client), timeout=15)
            emit("READY", host=host)
        return
    async with await asyncio.wait_for(
        create_using_mobdev2(hostname=request["host"], udid=request["udid"]), timeout=20
    ) as lockdown:
        _, container = await asyncio.wait_for(lookup(InstallationProxyService, lockdown), timeout=20)
        if request["action"] == "inspect":
            emit("READY")
            return
        package = Path(request["ipa"])
        with package.open("rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 2_000_000_000:
                raise UpdateStopped("invalid_signed_ipa")
            expected = archive_info(source)
            source.seek(0)
            await stream_upgrade(lockdown, InstallationProxyService, AfcService,
                                 source, info.st_size, request["sha256"], emit)
        emit("VERIFYING_INSTALLATION")
        app, after = await asyncio.wait_for(lookup(InstallationProxyService, lockdown), timeout=20)
        verify_update(app, after, container, expected)
        emit("COMPLETED", upgrade_confirmed=True, data_container_preserved=True)


def view(path):
    """Display persisted broker status in the workstation's interactive session."""
    import tkinter as tk
    from tkinter import ttk
    state_file = Path(path)
    if not state_file.is_absolute() or not re.fullmatch(r"[a-f0-9]{32}\.json", state_file.name) or state_file.parent.name != "broker-requests":
        raise UpdateStopped("invalid_progress_path")
    window = tk.Tk()
    window.title("FIFA16 Wi-Fi update")
    window.geometry("505x237")
    title, request, status, details = [tk.StringVar() for _ in range(4)]
    for variable in (title, request, status, details):
        ttk.Label(window, textvariable=variable, wraplength=460).pack(anchor="w", padx=20, pady=(10, 0))
    bar = ttk.Progressbar(window, length=460)
    bar.pack(anchor="w", padx=20, pady=10)
    last_terminal = False
    displayed_stage = ""

    def update():
        nonlocal last_terminal, displayed_stage
        try:
            with state_file.open("rb") as stream:
                item = json.loads(stream.read(32769))
            if item["kind"] != "ios_install" or item.get("transport") != "lan" or item["id"] != state_file.stem:
                raise ValueError("Unexpected progress record")
            stage = item["stage"]
            title.set(Path(item["path"]).name)
            request.set("Request " + item["id"])
            status.set(stage.replace("_", " ").capitalize())
            elapsed = max(0, int(item.get("finished_at", time.time()) - item["created_at"]))
            transfer = ""
            if stage == "TRANSFERRING" and type(item.get("bytes_sent")) is int and type(item.get("total_bytes")) is int:
                transfer = f" · {item['bytes_sent']:,} / {item['total_bytes']:,} bytes"
            details.set(
                f"{time.strftime('%H:%M:%S', time.localtime(item['created_at']))} · {elapsed}s elapsed"
                + transfer + (f" · {item['reason']}" if item.get("reason") else "")
            )
            pct = item.get("percent")
            if type(pct) in (int, float):
                bar.stop()
                bar.configure(mode="determinate", value=pct)
            elif stage != displayed_stage:
                bar.configure(mode="indeterminate")
                bar.start(40)
            displayed_stage = stage
            if item["status"] in ("succeeded", "failed", "blocked", "interrupted"):
                bar.stop()
                if not last_terminal:
                    last_terminal = True
                    window.bell()
                    window.deiconify()
                    window.lift()
        except (OSError, ValueError, KeyError, TypeError):
            status.set("Waiting for local update status")
        window.after(750, update)
    update()
    window.mainloop()


def main():
    logging.disable(logging.CRITICAL)
    if len(sys.argv) == 3 and sys.argv[1] == "--view":
        view(sys.argv[2])
        return 0
    if len(sys.argv) != 1:
        return 2
    try:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise UpdateStopped("invalid_request")
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise UpdateStopped("invalid_request")
        asyncio.run(asyncio.wait_for(execute(request), timeout=1800))
    except UpdateStopped as exc:
        emit("BLOCKED", reason=str(exc))
        return 2
    except Exception:
        emit("FAILED", reason="lan_operation_failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
