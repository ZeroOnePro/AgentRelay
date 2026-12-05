#!/usr/bin/python3
"""Operator-installed Claude Code scoped patch launcher.

Install outside all project/state roots; authenticate in a dedicated private
Claude home, inspect managed settings, then pin this file and the native CLI.
Never install or enable this launcher automatically from a project worker.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

LIMIT = 192000
SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"changes": {"type": "array", "maxItems": 40,
            "items": {"type": "object", "additionalProperties": False,
                      "properties": {k: {"type": "string"} for k in ("path", "before", "text")},
                      "required": ["path", "before", "text"]}}},
          "required": ["changes"]}


def private_config():
    path = Path(__file__).resolve().with_suffix(".json")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
            raise ValueError("Private local launcher configuration required")
        cfg = json.load(f)
    binary = Path(cfg["binary"])
    home = Path(cfg["auth_home"])
    if (not binary.is_absolute() or binary.resolve(strict=True) != binary
            or not binary.is_file() or not os.access(binary, os.X_OK)):
        raise ValueError("Pinned native Claude executable required")
    with binary.open("rb") as f:
        info = os.fstat(f.fileno())
        if (info.st_uid != os.getuid() or info.st_mode & 0o022 or f.read(4) != b"\x7fELF"):
            raise ValueError("Review the native Claude ELF and its ownership")
        f.seek(0)
        if hashlib.file_digest(f, "sha256").hexdigest() != cfg["binary_sha256"]:
            raise ValueError("Claude executable changed; review and re-pin locally")
    if (not home.is_absolute() or home.resolve(strict=True) != home or not home.is_dir()
            or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077):
        raise ValueError("Dedicated private Claude authentication home required")
    return cfg, binary, home


def main():
    if len(sys.argv) != 3 or sys.argv[1] != "--model" or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", sys.argv[2]):
        raise ValueError("Exact model argument required")
    cfg, binary, home = private_config()
    if sys.argv[2] != cfg["model"]:
        raise ValueError("Model not locally approved")
    raw = sys.stdin.buffer.read(48001)
    if len(raw) > 48000:
        raise ValueError("Scoped input too large")
    request = json.loads(raw)
    if not isinstance(request, dict) or set(request) != {"instruction", "files", "contract"}:
        raise ValueError("Invalid scoped request")
    # No project is mounted or passed as an argument. No model-accessible tools,
    # MCP servers, browser integration or session persistence. The operator must
    # review managed Claude configuration before pinning this launcher.
    argv = [str(binary), "-p", "--restricted", "--tools", "", "--disallowedTools", "*",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--setting-sources", "", "--no-chrome", "--no-session-persistence",
            "--permission-mode", "dontAsk", "--model", cfg["model"],
            "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
            "--max-turns", "3"]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8"}
    with tempfile.TemporaryDirectory(prefix="claude-scoped-") as directory, tempfile.TemporaryFile() as output:
        result = subprocess.run(argv, input=raw, stdout=output, stderr=subprocess.DEVNULL,
                                cwd=directory, env=env, timeout=120, check=False)
        if result.returncode:
            raise ValueError("Claude CLI failed; check local authentication and restrictions")
        output.seek(0)
        data = output.read(2 * LIMIT + 1)
        if len(data) > 2 * LIMIT:
            raise ValueError("Claude CLI output limit")
        response = json.loads(data)
    if response.get("is_error") or not isinstance(response.get("structured_output"), dict):
        raise ValueError("Claude did not return validated structured output")
    patch = response["structured_output"]
    if set(patch) != {"changes"} or not isinstance(patch["changes"], list):
        raise ValueError("Invalid structured patch")
    encoded = json.dumps(patch, ensure_ascii=False).encode()
    if len(encoded) > LIMIT:
        raise ValueError("Scoped patch output limit")
    sys.stdout.buffer.write(encoded + b"\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # Never print raw prompts, credentials, provider output or local paths.
        print("Claude scoped launcher failed; inspect local setup", file=sys.stderr)
        sys.exit(1)
