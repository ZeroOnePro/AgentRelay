"""Local provisioning, offline reuse, or explicit renewal. Never signs/installs."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from verify import openssl, validate

NAMES=("key.pem","cert.pem","cert.der","profile.mobileprovision")
MANUAL_LOGIN_POLICY = "explicit-local-no-fixed-cooldown"

def private_dir(p):
    s=p.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.getuid() or s.st_mode&0o077:
        raise ValueError("Unsafe private directory")

def private_file(p):
    s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_nlink!=1 or s.st_mode&0o077:
        raise ValueError("Unsafe private file")
    return p

def atomic_json(p,value):
    fd,name=tempfile.mkstemp(dir=p.parent,prefix=".pending-")
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(value,f); f.flush(); os.fsync(f.fileno())
        os.replace(name,p)
    finally:
        if os.path.exists(name):os.unlink(name)

def cached(root,udid,ca):
    pointer=root/"current.json"
    if not pointer.exists() and not pointer.is_symlink():
        raise ValueError("No validated signing material")
    item=json.loads(private_file(pointer).read_text())
    name=item["generation"]
    if not re.fullmatch(r"validated-[a-zA-Z0-9_-]{8,40}",name):
        raise ValueError("Invalid cache generation")
    d=root/name
    private_dir(d)
    for n in NAMES:private_file(d/n)
    expiry,pem=validate(d,udid,ca)
    if (d/"cert.pem").read_bytes()!=pem:
        raise ValueError("PEM certificate changed")
    return d,expiry

class AuthenticationCooldown(ValueError):
    def __init__(self, retry_after_seconds):
        self.retry_after_seconds = retry_after_seconds
        super().__init__("Authentication cooldown active")

def attempt_guard(root,kind,now=None):
    if kind not in ("login","renew"):raise ValueError("Invalid guard mode")
    # Manual login is already gated by a local TTY and the exclusive process lock.
    # Legacy timestamps are not server rate-limit responses. Do not read or mutate them.
    if kind == "login":
        return
    now=time.time() if now is None else now
    p=root/(kind+"-attempts.json")
    if p.exists() or p.is_symlink():
        attempts=json.loads(private_file(p).read_text())
        if not isinstance(attempts,list) or any(type(t) not in (int,float) or not math.isfinite(t) or t<0 or t>now for t in attempts):
            raise ValueError("Invalid login ledger")
    else: attempts=[]
    attempts=[t for t in attempts if now-t<86400]
    retry = max(0, max(attempts)+3600-now if attempts else 0,
                sorted(attempts)[-3]+86400-now if len(attempts)>=3 else 0)
    if retry > 0:
        raise AuthenticationCooldown(math.ceil(retry))
    # Reserve before contacting Apple; crashes cannot bypass this guard.
    atomic_json(p,attempts+[now])

def publish(root,d,expiry,pem):
    (d/"cert.pem").write_bytes(pem)
    for n in NAMES:private_file(d/n)
    stage=Path(tempfile.mkdtemp(prefix=".generation-",dir=root))
    gen=root/("validated-"+stage.name.removeprefix(".generation-"))
    try:
        for n in NAMES:
            with (stage/n).open("xb") as f, (d/n).open("rb") as source:
                shutil.copyfileobj(source,f); f.flush(); os.fsync(f.fileno())
        if gen.exists() or gen.is_symlink():raise ValueError("Generation collision")
        stage.rename(gen)
        atomic_json(root/"current.json",{"generation":gen.name,"expiry":expiry})
        return gen
    finally:
        if stage.exists():shutil.rmtree(stage)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--udid",required=True)
    p.add_argument("--apple-ca",required=True,type=Path,help="Locally reviewed Apple CA bundle")
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--renew",action="store_true",help="Use cached Apple session only")
    mode.add_argument("--login",action="store_true",help="Explicit interactive Apple login")
    p.add_argument("--account",help="Local Apple account label")
    p.add_argument("--anisette",help="Locally approved HTTPS endpoint; no default")
    p.add_argument("--provider",type=Path,help="Locally reviewed compiled provisioning binary")
    p.add_argument("--result-json", action="store_true", help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.result_json and a.login:p.error("Interactive login must retain the local prompt")
    if not re.fullmatch(r"[0-9A-Fa-f-]{24,40}",a.udid):p.error("Invalid UDID")
    online=a.renew or a.login
    if online and (not a.account or not a.anisette or not a.anisette.startswith("https://") or not a.provider):
        p.error("Online mode requires account, trusted endpoint and provider")
    if a.login and not sys.stdin.isatty():p.error("Local interactive login required")
    ca=a.apple_ca.resolve(strict=True)
    os.umask(0o077)
    root=Path.home()/".local/state/harness-fifa-provisioner"
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    private_dir(root)
    fd=os.open(root/"lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"r+") as lock:
        private_file(root/"lock")
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if not online:
            gen,expiry=cached(root,a.udid,ca)
        else:
            key=root/"key.pem"
            if not key.exists() and not key.is_symlink():
                if not a.login:raise ValueError("Local key absent; explicit login required")
                fd,tmp=tempfile.mkstemp(dir=root,prefix=".key-")
                try:
                    with os.fdopen(fd,"wb") as f:
                        subprocess.run(["/usr/bin/openssl","genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048"],stdout=f,stderr=subprocess.DEVNULL,check=True)
                    os.link(tmp,key)
                finally:os.unlink(tmp)
            private_file(key)
            provider=a.provider.resolve(strict=True)
            if not provider.is_file() or not os.access(provider,os.X_OK):raise ValueError("Provider not executable")
            with tempfile.TemporaryDirectory(dir=root,prefix="stage-") as tmp:
                d=Path(tmp)
                shutil.copyfile(key,d/"key.pem")
                (d/"public.der").write_bytes(openssl("pkey","-in",key,"-pubout","-outform","DER"))
                (d/"request.csr").write_bytes(openssl("req","-config","/dev/null","-new","-key",key,"-subj","/CN=Harness FIFA Provisioner"))
                provider_env = os.environ.copy()
                if a.anisette == "https://127.0.0.1:16969":
                    bundle = Path.home()/".local/share/fifa-anisette-v3/ca-bundle.pem"
                    private_dir(bundle.parent)
                    provider_env["SSL_CERT_FILE"] = str(private_file(bundle))
                    provider_env["NO_PROXY"] = "127.0.0.1"
                attempt_guard(root,"login" if a.login else "renew")
                subprocess.run([str(provider),str(d),a.udid,a.anisette,a.account,"login" if a.login else "renew"],env=provider_env,check=True,timeout=300)
                expiry,pem=validate(d,a.udid,ca)
                gen=publish(root,d,expiry,pem)
        if a.result_json:
            print(json.dumps({"generation": gen.name, "expiry": expiry}))
        else:
            print("Profile expires:",expiry)
if __name__=="__main__":
    try:main()
    except AuthenticationCooldown as error:
        raise SystemExit(f"Provisioning stopped: local automatic renewal cooldown active; retry after {error.retry_after_seconds} seconds. No Apple request sent.")
    except (ValueError,OSError,KeyError,subprocess.SubprocessError):
        raise SystemExit("Provisioning stopped: local prerequisites, validation or provider failure. No automatic retry.")
