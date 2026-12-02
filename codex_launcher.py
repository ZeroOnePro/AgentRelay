#!/usr/bin/env python3
"""Locally installed launcher for native Codex with a restricted Ollama relay.

Install this exact reviewed file outside project/state roots. Its companion
.json pins the absolute native Codex ELF binary and the one local Qwen model.
Requires Linux bubblewrap, socat and curl. No host HOME, credentials,
network namespace, project checkout, or arbitrary host sockets are mounted.
"""
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

MAX_BODY=32*1024*1024
GET_PATHS={"/api/tags","/api/version","/v1/models"}
POST_PATHS={"/api/show","/api/chat","/api/generate","/v1/chat/completions","/v1/responses"}

def valid_request(method,path,body,model):
    u=urlsplit(path)
    if u.scheme or u.netloc or u.query or u.fragment or u.path!=path:
        raise ValueError("Exact inference path required")
    if method=="GET" and path in GET_PATHS and not body:return
    if method!="POST" or path not in POST_PATHS:raise ValueError("Endpoint denied")
    payload=json.loads(body)
    if not isinstance(payload,dict) or payload.get("model",payload.get("name"))!=model:
        raise ValueError("Only pinned local model allowed")
    if payload.get("model",model)!=model or payload.get("name",model)!=model:
        raise ValueError("Model mismatch")

class Relay(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.0"
    def log_message(self,*args):pass
    def do_GET(self):self.forward()
    def do_POST(self):self.forward()
    def forward(self):
        conn=None
        try:
            if self.headers.get("Transfer-Encoding"):raise ValueError("Chunked requests denied")
            n=int(self.headers.get("Content-Length","0"))
            if not 0<=n<=MAX_BODY:raise ValueError("Body limit")
            body=self.rfile.read(n)
            if len(body)!=n:raise ValueError("Truncated request")
            valid_request(self.command,self.path,body,self.server.model)
            conn=http.client.HTTPConnection("127.0.0.1",11434,timeout=600)
            conn.request(self.command,self.path,body=body or None,headers={"Content-Type":"application/json","Accept":"application/json, text/event-stream"})
            response=conn.getresponse()
            if 300<=response.status<400:raise ValueError("Redirect denied")
            self.send_response(response.status)
            self.send_header("Content-Type",response.getheader("Content-Type","application/json"))
            self.send_header("Connection","close")
            self.end_headers()
            # read1 avoids buffering an entire SSE response before forwarding.
            while True:
                data=response.read1(65536)
                if not data:break
                self.wfile.write(data);self.wfile.flush()
        except (ValueError,KeyError,TypeError,UnicodeError,json.JSONDecodeError):
            try:self.send_error(403,"Inference route denied")
            except OSError:pass
        except (OSError,http.client.HTTPException):
            try:self.send_error(502,"Local Ollama unavailable")
            except OSError:pass
        finally:
            if conn:conn.close()
            self.close_connection=True

class UnixRelay(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads=True

def private_path(p):
    p=Path(p)
    if not p.is_absolute() or p.resolve()!=p or not p.is_dir() or p.stat().st_uid!=os.getuid() or p.stat().st_mode&0o077:
        raise ValueError("Private task directory required")
    return p

def local_config():
    p=Path(__file__).resolve().with_suffix(".json")
    st=p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_uid!=os.getuid() or st.st_mode&0o077:
        raise ValueError("Private local launcher configuration required")
    cfg=json.loads(p.read_text())
    if set(cfg)-{"codex","codex_sha256","model","context_window","allow_model_rotation"} or not {"codex","codex_sha256","model","context_window"}<=set(cfg):raise ValueError("Exact launcher configuration required")
    if type(cfg.get("allow_model_rotation",False)) is not bool:raise ValueError("Invalid local model rotation policy")
    context=cfg["context_window"]
    if type(context) is not int or not 8192<=context<=32768:raise ValueError("Context window must be 8192–32768")
    b=Path(cfg["codex"])
    if not b.is_absolute() or b.resolve()!=b or not b.is_file() or not os.access(b,os.X_OK):raise ValueError("Native Codex binary required")
    with b.open("rb") as f:
        if f.read(4)!=b"\x7fELF":raise ValueError("Pin native ELF, not a shell/npm shim")
        f.seek(0)
        if hashlib.file_digest(f,"sha256").hexdigest()!=cfg["codex_sha256"]:raise ValueError("Codex binary digest changed")
    m=cfg["model"]
    if not isinstance(m,str) or not re.fullmatch(r"qwen[a-zA-Z0-9_.:-]{0,94}",m) or any(x in m.lower() for x in ("cloud","remote")):raise ValueError("Local Qwen model required")
    return b,m,context,cfg.get("allow_model_rotation",False)

def main(argv):
    binary,model,context,rotation=local_config()
    if len(argv)<5 or argv[3]!="--":raise ValueError("Usage: launcher WORK SESSION -- CODEX_ARGS...")
    work,session=private_path(argv[1]),private_path(argv[2])
    if work.parent!=session.parent or work.name!="work" or session.name!="session":raise ValueError("Expected task-owned sibling directories")
    args=argv[4:]
    if args.count("--model")!=1 or "--oss" not in args or "--local-provider" not in args or args[args.index("--local-provider")+1]!="ollama":raise ValueError("Pinned local inference only")
    selected=args[args.index("--model")+1]
    if selected!=model and not (rotation and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}:codex-ctx32k-[0-9a-f]{16}",selected) and not re.search(r"cloud|remote|mlx",selected,re.I)):
        raise ValueError("Model not authorized by local rotation policy")
    model=selected
    if args[0]!="exec":raise ValueError("Expected native Codex exec")
    args=[*args[:1],"-c",f"model_context_window={context}","-c",f"model_auto_compact_token_limit={context*3//4}",*args[1:]]
    for tool in ("bwrap","socat","curl"):
        if not shutil.which(tool,path="/usr/bin:/bin"):raise ValueError("Missing isolation dependency: "+tool)
    with tempfile.TemporaryDirectory(prefix="codex-relay-") as td:
        sock=Path(td)/"ollama.sock"
        relay=UnixRelay(str(sock),Relay);relay.model=model
        os.chmod(sock,0o600)
        thread=threading.Thread(target=relay.serve_forever,daemon=True);thread.start()
        # No host network access; only the restricted Unix socket is mounted.
        # The inner relay listens on the private network namespace loopback.
        inner='socat TCP-LISTEN:11434,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/relay/ollama.sock & relay_pid=$!; for i in $(seq 1 30); do if curl --noproxy "*" -fsS --max-time 1 http://127.0.0.1:11434/api/version >/dev/null 2>&1; then exec /opt/codex "$@"; fi; kill -0 "$relay_pid" 2>/dev/null || break; sleep 0.2; done; echo "Local Ollama relay readiness failed" >&2; exit 125'
        cmd=["/usr/bin/bwrap","--unshare-all","--die-with-parent","--cap-drop","ALL","--clearenv",
             "--setenv","PATH","/usr/bin:/bin","--setenv","HOME","/home/worker","--setenv","CODEX_HOME","/home/worker/.codex",
             "--setenv","CODEX_OSS_BASE_URL","http://127.0.0.1:11434/v1","--setenv","OLLAMA_HOST","http://127.0.0.1:11434",
             "--setenv","LANG","C.UTF-8","--setenv","PYTHONDONTWRITEBYTECODE","1","--ro-bind","/usr","/usr"]
        for path in ("/bin","/lib","/lib64","/sbin"):
            if os.path.exists(path):cmd += ["--ro-bind",path,path]
        cmd += ["--proc","/proc","--dev","/dev","--tmpfs","/tmp","--dir","/home/worker",
                "--bind",str(session),"/home/worker/.codex","--bind",str(work),"/workspace",
                "--ro-bind",str(binary),"/opt/codex","--ro-bind",str(sock),"/relay/ollama.sock",
                "--chdir","/workspace","--","/bin/sh","-c",inner,"codex",*args]
        try:return subprocess.run(cmd,check=False).returncode
        finally:relay.shutdown();relay.server_close();thread.join(2)

if __name__=="__main__":
    try:sys.exit(main(sys.argv))
    except (ValueError,OSError,KeyError,IndexError) as e:
        print("Codex isolation launcher:",e,file=sys.stderr);sys.exit(125)
