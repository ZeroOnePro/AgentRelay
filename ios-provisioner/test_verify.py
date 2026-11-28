import unittest
import datetime as dt
from verify import TEAM,BUNDLE,check_profile
class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime.now(dt.timezone.utc)
        self.udid="a"*40
        self.p={"TeamIdentifier":[TEAM],"Entitlements":{"application-identifier":TEAM+"."+BUNDLE,"com.apple.developer.team-identifier":TEAM},"ProvisionedDevices":[self.udid],"DeveloperCertificates":[b"cert"],"CreationDate":self.now-dt.timedelta(days=1),"ExpirationDate":self.now+dt.timedelta(days=6)}
    def check(self):
        return check_profile(self.p,b"cert",self.udid,self.now)
    def test_valid(self):self.assertTrue(self.check())
    def test_team(self):
        self.p["TeamIdentifier"]=["WRONG"]
        with self.assertRaises(ValueError):self.check()
    def test_bundle(self):
        self.p["Entitlements"]["application-identifier"]=TEAM+".different"
        with self.assertRaises(ValueError):self.check()
    def test_device(self):
        self.p["ProvisionedDevices"]=[]
        with self.assertRaises(ValueError):self.check()
    def test_cert(self):
        self.p["DeveloperCertificates"]=[b"other"]
        with self.assertRaises(ValueError):self.check()
    def test_expired(self):
        self.p["ExpirationDate"]=self.now
        with self.assertRaises(ValueError):self.check()
    def test_enterprise(self):
        self.p["ProvisionsAllDevices"]=True
        with self.assertRaises(ValueError):self.check()

class CryptoTests(unittest.TestCase):
    def test_cms_key_and_profile(self):
        import tempfile, pathlib, plistlib, os
        from verify import validate, openssl
        with tempfile.TemporaryDirectory() as tmp:
            d=pathlib.Path(tmp)
            key=d/"key.pem"; cert=d/"cert.pem"; der=d/"cert.der"
            openssl("req","-config","/dev/null","-x509","-newkey","rsa:2048","-nodes","-keyout",key,"-out",cert,"-subj","/CN=synthetic-test-only","-days","2")
            os.chmod(key,0o600)
            der.write_bytes(openssl("x509","-in",cert,"-outform","DER"))
            udid="a"*40
            now=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
            payload={"TeamIdentifier":[TEAM],"Entitlements":{"application-identifier":TEAM+"."+BUNDLE,"com.apple.developer.team-identifier":TEAM},"ProvisionedDevices":[udid],"DeveloperCertificates":[der.read_bytes()],"CreationDate":now-dt.timedelta(minutes=1),"ExpirationDate":now+dt.timedelta(days=1)}
            data=d/"test.plist";data.write_bytes(plistlib.dumps(payload))
            profile=d/"profile.mobileprovision"
            openssl("cms","-sign","-binary","-nodetach","-in",data,"-signer",cert,"-inkey",key,"-outform","DER","-out",profile)
            expiry,pem=validate(d,udid,cert)
            self.assertIn(b"BEGIN CERTIFICATE",pem)
            self.assertTrue(expiry)
            with self.assertRaises(ValueError):validate(d,"b"*40,cert)
            openssl("genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",key)
            with self.assertRaises(ValueError):validate(d,udid,cert)

if __name__=="__main__":unittest.main()

