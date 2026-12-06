"""Opt-in WSL E2E against the real, authenticated Streamable HTTP MCP server."""

import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


PACKAGE = {
    "name": "agentrelay-e2e", "version": "1.0.0", "scripts": {"test": "node --test"},
    "dependencies": {"is-number": "7.0.0"},
}
WEB_TEST = """
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { chromium } = require('playwright-core');
test('browser displays app', async () => {
  const server = http.createServer((_req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<main><h1>AgentRelay fixture</h1></main>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.BROWSER, chromiumSandbox: false,
                                      args: ['--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:' + server.address().port);
    assert.equal(await page.locator('h1').textContent(), 'AgentRelay fixture');
  } finally {
    if (browser) await browser.close();
    server.close();
  }
});
"""
LOCK = {
    "name": PACKAGE["name"], "version": PACKAGE["version"], "lockfileVersion": 3,
    "packages": {
        "": {"name": PACKAGE["name"], "version": PACKAGE["version"], "dependencies": PACKAGE["dependencies"]},
        "node_modules/is-number": {
            "version": "7.0.0", "resolved": "https://registry.npmjs.org/is-number/-/is-number-7.0.0.tgz",
            "integrity": "sha512-41Cifkg6e8TylSpdtTpeLVMqvSBEVzTttHvERD741+pnZ8ANv0004MRL43QKPDlK9cGvNp6NZWZUBlbGXYxxng==",
        },
    },
}
MEASUREMENTS = {"calls": 0, "response_bytes": 0}


async def call(session, tool, **args):
    result = await session.call_tool(tool, args)
    MEASUREMENTS["calls"] += 1
    MEASUREMENTS["response_bytes"] += len(result.model_dump_json().encode())
    if result.isError:
        raise AssertionError((tool, [x.text for x in result.content]))
    return result.structuredContent or json.loads(result.content[0].text)


async def job(session, response, project="app"):
    result = await call(session, "chat_job", project=project, job_id=response["id"], wait_seconds=15)
    assert result["status"] not in ("queued", "running"), result
    print(f"{project} {result['request_id']}: {result['status']} exit={result['exit_code']}", flush=True)
    return result


def require(result, status, text=""):
    assert (result["status"], text in result["log"]) == (status, True), result
    return result


async def command(session, request, *argv, project="app"):
    return await call(session, "chat_run", project=project, request_id=request, argv=list(argv))


async def exercise(url, token, source, port, browser):
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                discovered = await session.list_tools()
                assert {t.name for t in discovered.tools} >= {"chat_run", "chat_install_npm", "chat_checkpoint"}
                await call(session, "chat_create", project="app")
                await call(session, "chat_create", project="reference", source="reference")
                result = await call(session, "chat_read", project="reference", path="README.md")
                assert result["text"] == "Local reviewed source\n"
                for path in (".env.local", "outside-link", "../app/package.json"):
                    result = await session.call_tool("chat_read", {"project": "reference", "path": path})
                    assert result.isError, path
                inspected = await call(session, "chat_inspect", project="reference", request_id="inventory")
                require(await job(session, inspected, "reference"), "succeeded", "README.md")
                blocked = await session.call_tool("chat_run", {"project": "reference", "request_id": "readonly",
                                                              "argv": ["true"]})
                assert blocked.isError
                lock_entry = await call(session, "chat_npm_metadata", project="app", name="is-number",
                                        version="7.0.0")
                assert lock_entry["integrity"] == LOCK["packages"]["node_modules/is-number"]["integrity"]
                if browser:
                    playwright = await call(session, "chat_npm_metadata", project="app", name="playwright-core",
                                            version="1.58.2")
                    PACKAGE["dependencies"]["playwright-core"] = playwright["version"]
                    LOCK["packages"]["node_modules/playwright-core"] = {
                        key: playwright[key] for key in ("version", "resolved", "integrity", "engines", "bin")
                    }
                for name, value in (("package.json", PACKAGE), ("package-lock.json", LOCK)):
                    await call(session, "chat_write", project="app", path=name, text=json.dumps(value),
                               expected_sha256="NEW")
                npm = await call(session, "chat_install_npm", project="app", request_id="install")
                probe = f"""import errno, os, socket, sys
assert all(not os.path.exists(path) for path in (sys.argv[1], '../app', '/mnt/c', '/etc/sudoers'))
with socket.socket() as conn:
    assert conn.connect_ex(('127.0.0.1', {port})) != 0
try:
    socket.socket(socket.AF_VSOCK)
except OSError as error:
    assert error.errno == errno.EPERM, error
else:
    raise AssertionError('Unexpected host socket access')
print('project, host and network boundaries verified')
"""
                await call(session, "chat_create", project="isolation")
                reference = await command(session, "scope-probe", "python3", "-c", probe, str(source),
                                          project="isolation")
                require(await job(session, reference, "isolation"), "succeeded", "boundaries verified")
                require(await job(session, npm), "succeeded", "Verified registry tarballs")
                require(await job(session, await command(
                    session, "init", "/bin/bash", "-ec",
                    "mkdir src && git init -q && printf 'node_modules/\n' > .gitignore",
                )), "succeeded")
                await call(session, "chat_write", project="app", path="src/value.js",
                           text="module.exports = value => !require('is-number')(value);\n",
                           expected_sha256="NEW")
                await call(session, "chat_write", project="app", path="src/value.test.js",
                           text="const test=require('node:test'); const assert=require('node:assert/strict');"
                                "const isNumeric=require('./value'); "
                                "test('numeric strings',()=>assert.equal(isNumeric('2'), true));\n",
                           expected_sha256="NEW")
                failed = require(await job(session, await command(session, "failing-test", "npm", "test")),
                                 "failed", "numeric strings")
                assert failed["exit_code"] != 0 and "false !== true" in failed["log"]
                assert failed["diagnostics"]["tap_counts"]["fail"] == 1
                original = await call(session, "chat_read", project="app", path="src/value.js")
                line = original["text"]
                patch = "--- a/src/value.js\n+++ b/src/value.js\n@@ -1 +1 @@\n-" + line + "+" + line.replace("=> !", "=> ")
                require(await job(session, await call(session, "chat_patch", project="app", request_id="fix",
                                                       patch=patch)), "succeeded")
                pipeline = await call(session, "chat_pipeline", project="app", request_id="passing-test",
                                      commands=[["node", "--check", "src/value.js"], ["npm", "test"]])
                passed = require(await job(session, pipeline),
                                 "succeeded", "# pass 1")
                if browser:
                    await call(session, "chat_write", project="app", path="src/browser.e2e.cjs", text=WEB_TEST,
                               expected_sha256="NEW")
                    require(await job(session, await command(session, "browser", "env",
                                                               "BROWSER=/browser/" + browser.name, "node", "--test",
                                                               "src/browser.e2e.cjs")), "succeeded", "browser displays app")
                commit = require(await job(session, await command(
                    session, "commit", "/bin/bash", "-ec",
                    "git add . && git commit -qm 'Implement numeric check' "
                    "&& git diff --exit-code && git rev-parse HEAD",
                )), "succeeded")
                assert len(commit["log"].strip()) == 40
                background = await command(session, "background", "bash", "-ec",
                                           "sleep 300 & echo child-started; wait")
                for _ in range(25):
                    page = await call(session, "chat_job", project="app", job_id=background["id"])
                    if "child-started" in page["log"]:
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("Child did not start")
                await call(session, "chat_cancel", project="app", job_id=background["id"])
                require(await job(session, background), "cancelled")
                limited = await command(session, "bounded-log", "python3", "-c", "print('x' * 800000)")
                require(await job(session, limited), "log_limit")
                saved = f"Verified {passed['id']}; local Git {commit['log'].strip()}"
                await call(session, "chat_checkpoint", project="app", text=saved, expected_revision=0)
                crash = await command(session, "server-crash", "bash", "-ec", "echo crash-fixture-ready; sleep 300")
                for _ in range(25):
                    running = await call(session, "chat_job", project="app", job_id=crash["id"])
                    if "crash-fixture-ready" in running["log"]:
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("Crash fixture did not start")
                print(f"Fixture Git commit {commit['log'].strip()}", flush=True)
    return saved, crash["id"]


async def reconnect(url, token, expected, interrupted):
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                context = await call(session, "chat_workspace", project="app")
                assert context["context"]["text"] == expected
                assert {j["status"] for j in context["recent_jobs"]} >= {"failed", "succeeded", "cancelled"}
                require(await job(session, {"id": interrupted}), "interrupted", "crash-fixture-ready")
                require(await job(session, await command(session, "git-after-restart", "git", "log", "-1",
                                                          "--format=%s")), "succeeded", "Implement numeric check")


def start(config, port, output):
    proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name("agentrelay_mcp.py")),
                             "--config", str(config), "--port", str(port)],
                            stdout=output, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/mcp"
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            response = httpx.post(url, json={}, trust_env=False, timeout=0.25)
            if response.status_code == 401:
                return proc, url
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    stop(proc)
    raise AssertionError("MCP server did not start or unauthenticated calls were not rejected")


def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    browser = Path(os.environ["AGENTRELAY_E2E_BROWSER"]).expanduser() if "AGENTRELAY_E2E_BROWSER" in os.environ else None
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="agentrelay-wsl-e2e-") as temp:
        home = Path(temp)
        source = home / "reference"
        source.mkdir()
        (source / "README.md").write_text("Local reviewed source\n")
        (source / ".env.local").write_text("synthetic")
        (source / "outside-link").symlink_to(home / "config.json")
        token = secrets.token_urlsafe(32)
        config = home / "config.json"
        config.touch(mode=0o600)
        settings = {
            "workspace": str(home / "projects"), "state": str(home / "state"),
            "source_projects": {"reference": str(source)}, "npm_registry": True,
            "read_only_projects": ["reference"],
            "auth": {"mode": "bearer", "token": token},
        }
        if browser:
            settings["browser_executable"] = str(browser)
        config.write_text(json.dumps(settings))
        proc = None
        with (home / "server.log").open("wb") as output:
            try:
                proc, url = start(config, port, output)
                print("MCP: unauthenticated POST rejected with HTTP 401", flush=True)
                saved, interrupted = asyncio.run(exercise(url, token, source, port, browser))
                proc.kill()
                proc.wait()
                proc, url = start(config, port, output)
                asyncio.run(reconnect(url, token, saved, interrupted))
                base = url.removesuffix("/mcp")
                assert httpx.get(base + "/dashboard/state", trust_env=False).status_code == 401
                assert "AgentRelay" in httpx.get(base + "/dashboard", trust_env=False).text
                dashboard = httpx.get(base + "/dashboard/state?project=app", trust_env=False,
                                      headers={"Authorization": f"Bearer {token}"})
                assert dashboard.raise_for_status().json()["context"]["text"] == saved
                print("Dashboard: authenticated state verified; unauthenticated request denied", flush=True)
                print("MCP fixture tool measurements (successful calls): " + json.dumps(MEASUREMENTS), flush=True)
            except Exception:
                print((home / "server.log").read_text(errors="replace")[-5000:], file=sys.stderr)
                raise
            finally:
                stop(proc)


if __name__ == "__main__":
    main()
