#!/usr/bin/env python3
"""Run an explicitly approved local Docker build. Never run from the MCP sandbox."""
import json
import sys
import server

def approve(summary):
    print(json.dumps(summary,indent=2,ensure_ascii=False))
    print("Review the staged Dockerfile and context before approving.")
    print("The local Docker daemon is trusted. Base image pulls and remote ADD may use network even with RUN network disabled.")
    print("No host mounts, secrets, privileged containers or Docker credentials are supplied by this helper.")
    token="BUILD "+summary["id"][:12]
    try:
        with open("/dev/tty","r",encoding="utf-8") as reader, open("/dev/tty","w",encoding="utf-8") as writer:
            writer.write("To approve this exact staged context, type "+token+": ")
            writer.flush()
            response=reader.readline()
            if response.strip()==token:
                print("Approval accepted.",flush=True)
                return True
            print("Approval not granted: "+("terminal input ended" if not response else "token did not match")+". No build started.",file=sys.stderr)
            return False
    except OSError as exc:
        print("Interactive approval unavailable: "+str(exc),file=sys.stderr)
        return False

if __name__=="__main__":
    server.recover_projects()
    if len(sys.argv)!=2:
        raise SystemExit("Usage: python3 local-docker-build.py REQUEST_ID")
    try:
        result=server.execute_local_docker_build(sys.argv[1],approve)
    except server.DockerPreflightError as exc:
        print("FAIL: "+str(exc),file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(result,indent=2,ensure_ascii=False))
    raise SystemExit(0 if result["status"]=="succeeded" else 1)
