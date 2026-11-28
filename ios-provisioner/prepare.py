"""Local interactive provisioning only. Never invokes zsign or installation."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from verify import openssl, validate

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--udid",required=True)
    p.add_argument("--anisette",required=True,help="Explicitly trusted HTTPS endpoint; no default")
    p.add_argument("--apple-ca",required=True,type=Path,help="Locally verified Apple CA bundle")
    p.add_argument("--provider",required=True,type=Path,help="Locally reviewed compiled provisioning binary")
    a=p.parse_args()
    if not re.fullmatch(r"[0-9A-Fa-f-]{24,40}",a.udid):
        p.error("Invalid UDID")
    if not a.anisette.startswith("https://"):
        p.error("HTTPS required")
    os.umask(0o077)
    root=Path.home()/".local/state/harness-fifa-provisioner"
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode&0o077:
        raise SystemExit("Unsafe local state directory")
    with (root/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        key=root/"key.pem"
        if key.is_symlink():raise SystemExit("Unsafe key path")
        if not key.exists():
            with key.open("xb") as f:
                subprocess.run(["/usr/bin/openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048"],stdout=f,stderr=subprocess.DEVNULL,check=True)
        if key.stat().st_mode&0o077 or key.stat().st_uid!=os.getuid():
            raise SystemExit("Unsafe private key")
        with tempfile.TemporaryDirectory(dir=root,prefix="stage-") as tmp:
            d=Path(tmp)
            shutil.copyfile(key,d/"key.pem")
            (d/"public.der").write_bytes(openssl("pkey","-in",key,"-pubout","-outform","DER"))
            (d/"request.csr").write_bytes(openssl("req","-new","-key",key,"-subj","/CN=Harness FIFA Provisioner"))
            subprocess.run([str(a.provider.resolve(strict=True)),str(d),a.udid,a.anisette],check=True,timeout=300)
            expiry,pem=validate(d,a.udid,a.apple_ca.resolve(strict=True))
            # A generation directory becomes visible only after all checks pass.
            (d/"cert.pem").write_bytes(pem)
            gen=Path(tempfile.mkdtemp(prefix="validated-",dir=root))
            for name in ("key.pem","cert.pem","profile.mobileprovision"):
                shutil.copyfile(d/name,gen/name)
            print("Validated zsign inputs:",gen)
            print("Profile expires:",expiry)
            print("No IPA signed or installed.")
if __name__=="__main__":
    main()
