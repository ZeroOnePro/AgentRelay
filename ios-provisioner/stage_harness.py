"""Explicit local transfer of validated material into the existing Harness PEM broker.
No new policy, signing, install, account action or overwrite.
"""
import argparse
import ctypes
import os
from pathlib import Path
import shutil
import sys
import tempfile
from prepare import cached, private_dir

def stage_to_broker(cache_root,state,udid,ca):
    private_dir(state)
    target=state/"ios-signing"
    if target.exists() or target.is_symlink():
        raise ValueError("Existing broker signing directory preserved")
    policy=state/"ios-install-policy.json"
    if policy.exists() or policy.is_symlink():
        raise ValueError("Existing broker approval preserved")
    generation,_=cached(cache_root,udid,ca)
    oldmask=os.umask(0o077)
    tmp=None
    try:
        tmp=Path(tempfile.mkdtemp(prefix=".ios-signing-",dir=state))
        for name in ("key.pem","cert.pem","profile.mobileprovision"):
            with (generation/name).open("rb") as src,(tmp/name).open("xb") as dst:
                shutil.copyfileobj(src,dst);dst.flush();os.fsync(dst.fileno())
        # Linux atomic no-replace publication. Never replace an empty existing directory.
        libc=ctypes.CDLL(None,use_errno=True)
        rename=libc.renameat2
        rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
        rename.restype=ctypes.c_int
        if rename(-100,os.fsencode(tmp),-100,os.fsencode(target),1)!=0:
            raise OSError(ctypes.get_errno(),"Signing directory publication refused")
        return target
    finally:
        if tmp is not None and tmp.exists():shutil.rmtree(tmp)
        os.umask(oldmask)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--apple-ca",type=Path,required=True)
    a=p.parse_args()
    if not sys.stdin.isatty():raise SystemExit("Local interactive terminal required")
    installed=Path.home()/".local/share/wsl-dev-harness"
    # Use installed Harness policy validation, not the dirty source checkout.
    sys.path.insert(0,str(installed))
    import server
    if Path(server.__file__).resolve()!=(installed/"server.py").resolve():
        raise ValueError("Unexpected Harness module")
    server.recover_projects()
    device=server.ios_policy("fifa16")
    if device["process"]!="fifa":raise ValueError("Expected registered FIFA device")
    if input("Stage validated materials into existing broker? Type STAGE: ")!="STAGE":
        raise SystemExit("No material staged")
    root=Path.home()/".local/state/harness-fifa-provisioner"
    stage_to_broker(root,server.STATE,device["udid"],a.apple_ca.resolve(strict=True))
    print("Materials staged. Existing local approval process remains required. No signing/install.")
if __name__=="__main__":
    main()
