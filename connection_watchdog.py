#!/usr/bin/env python3
"""Independent MCP/tunnel watchdog. Never restarts the development server."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

SERVER = "wsl-dev-harness.service"
TUNNEL = "wsl-dev-harness-tunnel.service"
BASE = Path.home() / ".local/share/wsl-dev-harness"
HEALTH = Path.home() / ".local/share/openai-tunnel/health.url"
STATE = Path.home() / ".local/state/wsl-dev-harness/connection-watchdog.json"
THRESHOLD = 3
COOLDOWN = 300

def run(argv, timeout):
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout,
                              check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

def active(unit):
    return run(["systemctl", "--user", "is-active", "--quiet", unit], 5)

def local_mcp():
    # Fresh SDK session: initialize, discovery, read-only tool call.
    return run([str(BASE / ".venv/bin/python"), str(BASE / "probe.py")], 12)

def ready():
    try:
        url = HEALTH.read_text().strip()
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", url):
            return False
        port = int(url.rsplit(":", 1)[1])
        if not 1 <= port <= 65535:
            return False
        # Never use environment proxies or follow redirects to other endpoints.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(url + "/readyz", timeout=5) as response:
            return response.status == 200 and response.read(64).strip() == b"ready"
    except (OSError, ValueError):
        return False

def decide(previous, server_active, tunnel_active, mcp_ok, tunnel_ready, now):
    last = previous.get("last_restart", 0)
    failures = previous.get("failures", 0)
    if not server_active or not tunnel_active:
        return {"failures": 0, "last_restart": last}, "inactive_skip"
    if not mcp_ok:
        return {"failures": 0, "last_restart": last}, "local_mcp_unhealthy"
    if tunnel_ready:
        return {"failures": 0, "last_restart": last}, "healthy"
    failures = min(THRESHOLD, failures + 1)
    if failures >= THRESHOLD and now >= last + COOLDOWN:
        return {"failures": 0, "last_restart": now}, "restart_tunnel"
    return {"failures": failures, "last_restart": last}, "tunnel_unready"

def load_state():
    try:
        value = json.loads(STATE.read_text())
        count, last = value["failures"], value["last_restart"]
        if type(count) is int and 0 <= count <= THRESHOLD and type(last) in (float, int) and 0 <= last <= time.time() + COOLDOWN:
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Invalid/missing state cannot authorize an immediate restart.
    return {"failures": 0, "last_restart": 0}

def save_state(state):
    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".connection-watchdog-", dir=STATE.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, STATE)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recover", action="store_true",
                        help="Allow bounded restart of the existing tunnel service only")
    args = parser.parse_args()
    s, t = active(SERVER), active(TUNNEL)
    m = local_mcp() if s and t else False
    r = ready() if m else False
    state, decision = decide(load_state(), s, t, m, r, time.time())
    if decision == "restart_tunnel":
        if not args.recover:
            print("MCP_WATCHDOG tunnel_unready_recovery_not_enabled")
            return 1
        # Recheck service state to avoid starting a deliberately stopped service.
        if not (active(SERVER) and active(TUNNEL)):
            print("MCP_WATCHDOG recovery_skipped_service_inactive")
            return 0
        if ready():
            save_state({"failures": 0, "last_restart": load_state()["last_restart"]})
            print("MCP_WATCHDOG recovered_before_restart")
            return 0
        if not local_mcp():
            print("MCP_WATCHDOG recovery_skipped_local_mcp_unhealthy")
            return 1
        save_state(state)  # Persist cooldown before issuing any restart.
        ok = run(["systemctl", "--user", "try-restart", TUNNEL], 240)
        if not ok:
            print("MCP_WATCHDOG tunnel_restart_failed")
            return 1
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if active(TUNNEL) and ready() and local_mcp():
                print("MCP_WATCHDOG tunnel_restart_local_verified")
                return 0
            time.sleep(2)
        print("MCP_WATCHDOG tunnel_restart_readiness_unverified")
        return 1
    if args.recover:
        save_state(state)
    print("MCP_WATCHDOG " + decision)
    return 0 if decision in ("healthy", "inactive_skip", "tunnel_unready") else 1

if __name__ == "__main__":
    sys.exit(main())
