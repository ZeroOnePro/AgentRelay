import asyncio
import hashlib
import io
import unittest

import windows_lan_update as w


class LanWorkerTest(unittest.TestCase):
    def test_request_rejects_scan_usb_and_arbitrary_package(self):
        valid = {"action": "inspect", "host": "172.30.1.30", "udid": "A" * 40}
        w.validate_request(valid)
        for change in ({"host": "8.8.8.8"}, {"host": "localhost"}, {"host": "169.254.10.1"},
                       {"action": "uninstall"}, {"action": "command"}, {"udid": "*"}, {"usb": True},
                       {"action": "upgrade", "ipa": "/demo/other.ipa", "sha256": "1" * 64}):
            with self.subTest(change=change), self.assertRaises(w.UpdateStopped):
                w.validate_request({**valid, **change})

    def test_discovery_uses_exact_pair_and_private_ipv4(self):
        req = {"action":"discover","host":"172.30.1.30","udid":"A"*40}
        w.validate_request(req)
        class Client:
            def __init__(self, udid, paired=True):
                self.udid, self.paired, self.closed = udid, paired, False
            async def close(self): self.closed = True
        wrong, public, right = Client("B"*40), Client(req["udid"]), Client(req["udid"])
        async def fail(**kwargs):
            self.assertEqual(kwargs,{"hostname":req["host"],"udid":req["udid"]})
            raise TimeoutError()
        async def browse(**kwargs):
            self.assertEqual(kwargs,{"udid":req["udid"],"only_paired":True,"timeout":8})
            yield "172.30.1.31", wrong
            yield "8.8.8.8", public
            yield "172.30.1.32", right
        host, client = asyncio.run(w.find_registered_endpoint(req,fail,browse,(TimeoutError,)))
        self.assertEqual(host,"172.30.1.32")
        self.assertIs(client,right)
        self.assertTrue(wrong.closed and public.closed)
        self.assertFalse(right.closed)
        async def no_match(**kwargs):
            if False: yield
        with self.assertRaisesRegex(w.UpdateStopped,"registered_lan_device_unreachable"):
            asyncio.run(w.find_registered_endpoint(req,fail,no_match,(TimeoutError,)))
        async def direct(**kwargs): return right
        async def never(**kwargs):
            self.fail("discovery must not run on healthy fixed endpoint")
            if False: yield
        self.assertEqual(asyncio.run(w.find_registered_endpoint(req,direct,never,(TimeoutError,))), (req["host"],right))

    def test_registered_pair_record_missing_and_available(self):
        request = {"udid": "A" * 40}
        async def missing(udid, folder):
            self.assertEqual(udid, request["udid"])
            self.assertIsNone(folder)
            return []
        async def available(udid, folder):
            return [{"HostID": "synthetic"}]
        async def unavailable(udid, folder):
            raise TimeoutError()
        with self.assertRaisesRegex(w.UpdateStopped, "registered_lan_pair_record_missing"):
            asyncio.run(w.require_registered_pair_record(request, missing))
        with self.assertRaisesRegex(w.UpdateStopped, "registered_lan_pair_record_unavailable"):
            asyncio.run(w.require_registered_pair_record(request, unavailable))
        self.assertIsNone(asyncio.run(w.require_registered_pair_record(request, available)))

    def test_identity_and_data_container_required(self):
        container = "/var/mobile/Containers/Data/Application/" + "01234567-89ab-cdef-0123-456789abcdef"
        app = {"CFBundleIdentifier": w.BUNDLE, "ApplicationIdentifier": w.APP_ID, "Container": "/private" + container,
               "CFBundleVersion": "9", "CFBundleShortVersionString": "9.0"}
        self.assertEqual(w.app_identity(app), container)
        for change in ({"ApplicationIdentifier": None}, {"ApplicationIdentifier": "Other.app"},
                       {"Container": None}, {"TeamIdentifier": ["OTHERTEAM"]},
                       {"Entitlements": {"application-identifier": "OTHER.app"}}):
            with self.subTest(change=change), self.assertRaises(w.UpdateStopped):
                w.app_identity({**app, **change})
        w.verify_update(app, container, container, ("9", "9.0"))
        with self.assertRaises(w.UpdateStopped):
            w.verify_update(app, "/changed", container, ("9", "9.0"))
        with self.assertRaises(w.UpdateStopped):
            w.verify_update(app, container, container, ("8", "8.0"))

    def test_upgrade_checks_stream_hash_before_device_command(self):
        class Channel:
            def __init__(self, lockdown):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *error):
                pass
        class Afc(Channel):
            async def makedirs(self, remote):
                self.remote = remote
            async def fopen(self, remote, mode):
                self.assert_stage(remote)
                if mode != "w":
                    raise ValueError("AFC accepts textual modes")
                return 1
            def assert_stage(self, remote):
                assert remote.startswith(w.STAGING + "/harness-") and remote.endswith(".ipa")
            async def fclose(self, handle):
                pass
            async def fwrite(self, handle, data):
                self.assert_stage(self.remote + "/harness-probe.ipa")
                writes.append(len(data))
            async def rm_single(self, remote, force):
                self.assert_stage(remote)
                removals.append(remote)
        class Install(Channel):
            async def send_package(self, action, options, callback, remote):
                commands.append(action)
                callback(28)
        payload = b"x" * (1024 * 1024 + 5)
        for expected in ("1" * 64, hashlib.sha256(payload).hexdigest()):
            commands, writes, removals, events = [], [], [], []
            test = w.stream_upgrade(None, Install, Afc, io.BytesIO(payload), len(payload), expected,
                                    lambda stage, **fields: events.append((stage, fields)))
            if expected == "1" * 64:
                with self.assertRaisesRegex(w.UpdateStopped, "transferred_bytes_hash_mismatch"):
                    asyncio.run(test)
                self.assertEqual(commands, [])
            else:
                asyncio.run(test)
                self.assertEqual(commands, ["Upgrade"])
                self.assertIn(("INSTALLING", {"percent": 28}), events)
            self.assertEqual(writes, [1024 * 1024, 5])
            self.assertEqual(len(removals), 1)


if __name__ == "__main__":
    unittest.main()
