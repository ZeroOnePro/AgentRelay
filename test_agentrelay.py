import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from agentrelay import Workspaces, components
from agentrelay_packages import public_tarballs
from agentrelay_mcp import SCOPE, Verifier


def npm_fixture():
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(b"fixture").digest()).decode()
    return {"packages": {"": {}, "node_modules/example": {
        "resolved": "https://registry.npmjs.org/example/-/example-1.0.0.tgz", "integrity": integrity,
    }}, "lockfileVersion": 3}


class AgentRelayTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.source = self.home / "source"
        self.source.mkdir()
        self.runtime = Workspaces(self.home / "projects", self.home / "state", imports={"known": self.source})
        self.addCleanup(self.runtime.close)

    def test_import_filters_and_preserves_source(self):
        outside = self.home / "private"
        outside.write_text("host-only")
        (self.source / "normal.txt").write_text("before")
        (self.source / ".env.local").write_text("credential")
        (self.source / "symlink.txt").symlink_to(outside)
        os.link(outside, self.source / "hardlink.txt")
        self.runtime.create("alpha", "known")
        work, _ = self.runtime.paths("alpha")
        self.assertEqual({p.name for p in work.iterdir()}, {"normal.txt"})
        original = self.runtime.file("alpha", "normal.txt")
        self.runtime.file("alpha", "normal.txt", "after", original["sha256"])
        self.assertEqual((self.source / "normal.txt").read_text(), "before")
        for path in ("../source/normal.txt", ".env.local", "/etc/passwd"):
            with self.assertRaises(ValueError):
                self.runtime.file("alpha", path)
        (work / "link").symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(OSError):
            self.runtime.file("alpha", "link/normal.txt")
        with self.assertRaises(ValueError):
            self.runtime.file("alpha", "normal.txt", "stale", original["sha256"])
        os.mkfifo(work / "pipe")
        with self.assertRaises(ValueError):
            self.runtime.file("alpha", "pipe")

    def test_workspace_lock_and_checkpoint(self):
        self.runtime.create("alpha")
        with self.assertRaises(BlockingIOError):
            Workspaces(self.home / "projects", self.home / "state")
        self.assertEqual(self.runtime.note("alpha", "repair test", 0)["revision"], 1)
        with self.assertRaises(ValueError):
            self.runtime.note("alpha", "wrong revision", 0)
        self.assertEqual(self.runtime.status("alpha")["context"]["text"], "repair test")
        with self.assertRaises(ValueError):
            components("../../source")

    def test_read_only_profile_is_not_a_command_filter(self):
        self.runtime.read_only = {"alpha"}
        self.runtime.create("alpha")
        self.assertEqual(self.runtime.status("alpha")["profile"], "read_only")
        with self.assertRaisesRegex(ValueError, "writes"):
            self.runtime.file("alpha", "README.md", "text", "NEW")
        for argv in (["true"], ["git", "status"]):
            with self.assertRaisesRegex(ValueError, "execution"):
                self.runtime.start("alpha", "read-only-command", ".", argv, 10)

    def test_duplicate_request_is_idempotent_and_edits_are_serialized(self):
        self.runtime.create("alpha")
        with patch.object(self.runtime.pool, "submit"):
            first = self.runtime.start("alpha", "same", ".", ["echo", "one"], 10)
            self.assertEqual(first, self.runtime.start("alpha", "same", ".", ["echo", "one"], 10))
            with self.assertRaisesRegex(ValueError, "different"):
                self.runtime.start("alpha", "same", ".", ["echo", "two"], 10)
            with self.assertRaisesRegex(ValueError, "busy"):
                self.runtime.file("alpha", "a.txt", "a", "NEW")
            self.assertTrue(self.runtime.cancel("alpha", first["id"])["cancel_requested"])

    def test_broker_rejects_arbitrary_network_and_unpinned_artifacts(self):
        lock = npm_fixture()
        self.assertEqual(len(public_tarballs(b"{}", json.dumps(lock))), 1)
        for url in ("https://example.invalid/x.tgz",
                    "https://registry.npmjs.org/example/-/example-1.0.0.tgz?data=x",
                    "https://registry.npmjs.org/other/-/other-1.0.0.tgz",
                    "https://registry.npmjs.org/example/-/example-1.0.0.tgz\r\nHeader: x"):
            lock["packages"]["node_modules/example"]["resolved"] = url
            # urllib strips control characters. They must be rejected before URL parsing.
            with self.assertRaises(ValueError):
                public_tarballs(b"{}", json.dumps(lock))


class AuthTest(unittest.IsolatedAsyncioTestCase):
    async def test_oauth_requires_owner_exact_audience_and_scope(self):
        audience = "https://relay.example.org/mcp"
        verifier = Verifier({
            "mode": "oauth", "subject": "owner", "introspection_url": "https://issuer.example.org/introspect",
            "introspection_client_id": "service-id", "introspection_client_secret": "fixture",
        }, audience)
        claims = {"active": True, "sub": "owner", "aud": [audience],
                  "exp": 4102444800, "scope": SCOPE, "client_id": "chat-client"}
        with patch("agentrelay_mcp.httpx.AsyncClient") as client:
            post = AsyncMock()
            client.return_value.__aenter__.return_value.post = post

            def send(value):
                post.return_value = httpx.Response(200, json=value, request=httpx.Request("POST", "https://issuer.example.org"))

            send(claims)
            self.assertEqual((await verifier.verify_token("test")).client_id, "chat-client")
            for update in ({"active": False}, {"sub": "other"}, {"aud": ["https://other.example.org/mcp"]},
                           {"exp": 1}, {"scope": ""}):
                send({**claims, **update})
                self.assertIsNone(await verifier.verify_token("test"))


if __name__ == "__main__":
    unittest.main()
