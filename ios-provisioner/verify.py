"""Validate locally received material before zsign; no network or signing."""
import datetime as dt
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

TEAM = "5Y369ZA474"
BUNDLE = "store.ipa.ios.fifaworld.5Y369ZA474"

def openssl(*args):
    return subprocess.run(["/usr/bin/openssl", *map(str,args)], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=30).stdout

def utc(v):
    if not isinstance(v, dt.datetime):
        raise ValueError("Invalid profile date")
    return v.replace(tzinfo=dt.timezone.utc) if v.tzinfo is None else v.astimezone(dt.timezone.utc)

def check_profile(p, cert_der, udid, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    ent = p.get("Entitlements", {})
    if p.get("TeamIdentifier") != [TEAM] or ent.get("application-identifier") != TEAM+"."+BUNDLE:
        raise ValueError("Signing identity mismatch")
    if ent.get("com.apple.developer.team-identifier") != TEAM:
        raise ValueError("Entitlement team mismatch")
    if p.get("ProvisionsAllDevices") or udid.casefold() not in {str(x).casefold() for x in p.get("ProvisionedDevices", [])}:
        raise ValueError("Registered device absent or wrong profile type")
    if cert_der not in p.get("DeveloperCertificates", []):
        raise ValueError("Certificate absent in profile")
    if utc(p["CreationDate"]) > now or utc(p["ExpirationDate"]) <= now + dt.timedelta(minutes=10):
        raise ValueError("Profile expired or expires too soon")
    return utc(p["ExpirationDate"]).isoformat()

def validate(directory, udid, ca):
    d=Path(directory)
    cert=d/"cert.der"; key=d/"key.pem"; profile=d/"profile.mobileprovision"
    for p in (cert,key,profile):
        if p.is_symlink() or not p.is_file() or p.stat().st_size>2_000_000 or p.stat().st_uid!=os.getuid() or p.stat().st_nlink!=1:
            raise ValueError("Unsafe or missing material")
    if key.stat().st_mode & 0o077:
        raise ValueError("Private key permissions too broad")
    # Verify CMS signature and chain against an explicitly trusted Apple CA bundle.
    raw=openssl("cms","-verify","-inform","DER","-in",profile,"-CAfile",ca,"-no-CApath","-no-CAstore","-purpose","any")
    cert_der=cert.read_bytes()
    expiry=check_profile(plistlib.loads(raw),cert_der,udid)
    openssl("x509","-inform","DER","-in",cert,"-checkend","600","-noout")
    cert_pub=openssl("x509","-inform","DER","-in",cert,"-pubkey","-noout")
    key_pub=openssl("pkey","-in",key,"-pubout")
    if cert_pub!=key_pub:
        raise ValueError("Private key mismatch")
    return expiry,openssl("x509","-inform","DER","-in",cert,"-outform","PEM")
