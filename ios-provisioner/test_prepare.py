import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from prepare import atomic_json, attempt_guard, cached, publish, private_file, AuthenticationCooldown
from verify import openssl, TEAM, BUNDLE
import plistlib

class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.oldmask=os.umask(0o077)
    def tearDown(self):
        os.umask(self.oldmask)
        self.tmp.cleanup()
    def test_guard_reserves_before_network(self):
        attempt_guard(self.root,"login",100000)
        with self.assertRaises(ValueError):
            attempt_guard(self.root,"login",100001)
        attempt_guard(self.root,"login",103600)
        attempt_guard(self.root,"login",107200)
        with self.assertRaises(ValueError):
            attempt_guard(self.root,"login",110800)
        attempt_guard(self.root,"login",186401)
    def test_cooldown_reports_exact_seconds_without_mutation(self):
        attempt_guard(self.root,"login",100000)
        ledger=self.root/"login-attempts.json"
        before=ledger.read_bytes()
        with self.assertRaises(AuthenticationCooldown) as error:
            attempt_guard(self.root,"login",100001)
        self.assertEqual(error.exception.retry_after_seconds,3599)
        self.assertEqual(ledger.read_bytes(),before)
        attempt_guard(self.root,"login",103600)
        attempt_guard(self.root,"login",107200)
        with self.assertRaises(AuthenticationCooldown) as error:
            attempt_guard(self.root,"login",110800)
        self.assertEqual(error.exception.retry_after_seconds,75600)
    def test_nonfinite_ledger_rejected(self):
        atomic_json(self.root/"login-attempts.json",[float("nan")])
        with self.assertRaisesRegex(ValueError,"Invalid login ledger"):
            attempt_guard(self.root,"login",100000)
    def test_separate_renew_guard(self):
        attempt_guard(self.root,"renew",100000)
        attempt_guard(self.root,"login",100001)
        with self.assertRaises(ValueError):attempt_guard(self.root,"renew",100002)
    def test_corrupt_ledger_fails_closed(self):
        atomic_json(self.root/"login-attempts.json",{"unexpected":True})
        with self.assertRaises(ValueError):attempt_guard(self.root,"login",100000)
    def test_missing_cache_fails_without_network(self):
        with patch("prepare.subprocess.run") as run:
            with self.assertRaises(ValueError):cached(self.root,"a"*40,self.root/"ca")
            run.assert_not_called()
    def test_symlink_and_unsafe_modes(self):
        x=self.root/"a";x.write_text("data")
        y=self.root/"b";y.symlink_to(x)
        with self.assertRaises(ValueError):private_file(y)
        x.chmod(0o644)
        with self.assertRaises(ValueError):private_file(x)
    def test_failed_publication_preserves_previous_generation(self):
        d=self.root/"stage";d.mkdir()
        for n in ("key.pem","cert.der","profile.mobileprovision"):(d/n).write_bytes(b"test")
        g=publish(self.root,d,"expiry",b"pem")
        before=(self.root/"current.json").read_bytes()
        with patch("prepare.atomic_json",side_effect=OSError("simulated error")):
            with self.assertRaises(OSError):publish(self.root,d,"next",b"pem")
        self.assertEqual(before,(self.root/"current.json").read_bytes())
        self.assertEqual((g/"cert.pem").read_bytes(),b"pem")
    def test_crypto_cache_reuse_and_tampering(self):
        d=self.root/"stage";d.mkdir()
        key=d/"key.pem";cert=d/"cert.pem";der=d/"cert.der"
        openssl("req","-config","/dev/null","-x509","-newkey","rsa:2048","-nodes","-keyout",key,"-out",cert,"-subj","/CN=synthetic-only","-days","2")
        der.write_bytes(openssl("x509","-in",cert,"-outform","DER"))
        udid="a"*40
        now=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        payload={"TeamIdentifier":[TEAM],"Entitlements":{"application-identifier":TEAM+"."+BUNDLE,"com.apple.developer.team-identifier":TEAM},"ProvisionedDevices":[udid],"DeveloperCertificates":[der.read_bytes()],"CreationDate":now-dt.timedelta(minutes=1),"ExpirationDate":now+dt.timedelta(days=1)}
        data=d/"profile.plist";data.write_bytes(plistlib.dumps(payload))
        openssl("cms","-sign","-binary","-nodetach","-in",data,"-signer",cert,"-inkey",key,"-outform","DER","-out",d/"profile.mobileprovision")
        from verify import validate
        expiry,pem=validate(d,udid,cert)
        g=publish(self.root,d,expiry,pem)
        self.assertEqual(cached(self.root,udid,cert),(g,expiry))
        (g/"cert.pem").write_bytes(b"tampered")
        with self.assertRaises(ValueError):cached(self.root,udid,cert)

class StageTests(unittest.TestCase):
    def test_no_overwrite_or_approval_change(self):
        from stage_harness import stage_to_broker
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);state=root/"state";state.mkdir(mode=0o700)
            gen=root/"gen";gen.mkdir(mode=0o700)
            for n in ("key.pem","cert.pem","profile.mobileprovision"):(gen/n).write_bytes(b"synthetic")
            with patch("stage_harness.cached",return_value=(gen,"expiry")):
                target=stage_to_broker(root,state,"a"*40,root/"ca")
                self.assertEqual((target/"key.pem").read_bytes(),b"synthetic")
                self.assertFalse((state/"ios-install-policy.json").exists())
                with self.assertRaises(ValueError):stage_to_broker(root,state,"a"*40,root/"ca")
                self.assertEqual((target/"key.pem").read_bytes(),b"synthetic")
    def test_existing_approval_blocks(self):
        from stage_harness import stage_to_broker
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);state=root/"state";state.mkdir(mode=0o700)
            (state/"ios-install-policy.json").write_text("old policy")
            with patch("stage_harness.cached") as c:
                with self.assertRaises(ValueError):stage_to_broker(root,state,"a"*40,root/"ca")
                c.assert_not_called()
            self.assertEqual((state/"ios-install-policy.json").read_text(),"old policy")

if __name__=="__main__":unittest.main()

