#!/usr/bin/env python3
"""Local operator integration checks using a disposable context and Git ref.

Run from the trusted source checkout, not a sandbox. Docker is opt-in and
requires the existing interactive build approval. Never alters existing files.
"""
import argparse
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import uuid
import server


def git(root,*args):
    return subprocess.check_output(['/usr/bin/git','-C',str(root),*args],
        env=dict(server.ENV),stderr=subprocess.STDOUT,timeout=20).decode().strip()


def index_hash(root):
    index=root/'.git'/'index'
    return hashlib.sha256(index.read_bytes()).hexdigest() if index.is_file() else None


async def check_git(call,project,root,folder):
    head=git(root,'rev-parse','HEAD')
    index_before=index_hash(root)
    branch='harness/smoke-'+uuid.uuid4().hex[:16]
    path=folder/'git-smoke.txt'
    data='WSL Dev Harness local integration smoke\n'
    path.write_text(data)
    rel=path.relative_to(root).as_posix()
    commit=None
    try:
        got=await call('git_commit_branch',{'project':project,'branch':branch,
            'expected_head':head,'message':'Disposable MCP Git integration smoke',
            'files':[{'path':rel,'expected_sha256':server.digest(data.encode())}]})
        commit=got['commit']
        assert got['parent']==head and got['pushed'] is False,got
        assert git(root,'rev-parse',branch)==commit
        assert git(root,'show',commit+':'+rel)==data.strip()
        assert git(root,'rev-parse','HEAD')==head,'HEAD changed during test'
        assert index_hash(root)==index_before,'Index changed during test'
        print('PASS real local MCP Git commit; HEAD and index unchanged')
    finally:
        # Delete only the exact test ref created by this invocation.
        if commit:
            git(root,'update-ref','-d','refs/heads/'+branch,commit)
            print('Removed disposable Git test ref:',branch)


def close_pending_request(request_id):
    # Local operator maintenance of this test's own record only.
    folder,_=server.read_build_record(request_id)
    with (folder/'operator.lock').open('a') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        _,record=server.read_build_record(request_id)
        if record['status']=='awaiting_approval':
            record.update(status='cancelled',finished_at=time.time(),
                          reason='Local integration smoke ended without execution')
            server.write_build_record(folder,record)


SMOKE_DOCKERFILE=b'FROM scratch\nCOPY docker-smoke.txt /docker-smoke.txt\n'
SMOKE_PAYLOAD=b'WSL Dev Harness smoke\n'


def approve_exact_smoke(summary):
    """Explicit local CLI approval ONLY for the two fixed synthetic files."""
    if summary.get('run_network') is not False or summary.get('run_network_mode')!='none':
        raise ValueError('Smoke approval requires RUN network disabled')
    if summary.get('dockerfile_sha256')!=server.digest(SMOKE_DOCKERFILE):
        raise ValueError('Smoke Dockerfile hash mismatch')
    stage=Path(summary['staged_context'])
    expected={'Dockerfile':SMOKE_DOCKERFILE,'docker-smoke.txt':SMOKE_PAYLOAD}
    if stage.is_symlink() or set(p.name for p in stage.iterdir())!=set(expected):
        raise ValueError('Smoke context contains unexpected entries')
    for name,data in expected.items():
        path=stage/name
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink!=1 or path.read_bytes()!=data:
            raise ValueError('Smoke context contents changed: '+name)
    if server.fingerprint_context(stage)!=(summary['context_sha256'],2) or summary['file_count']!=2:
        raise ValueError('Smoke context fingerprint mismatch')
    print('APPROVED: explicit local CLI consent for exact synthetic smoke context',flush=True)
    return True


async def check_docker(call,project,root,folder,approve_smoke=False):
    dockerfile=folder/'Dockerfile'
    dockerfile.write_bytes(SMOKE_DOCKERFILE)
    (folder/'docker-smoke.txt').write_bytes(SMOKE_PAYLOAD)
    got=await call('request_docker_build',{'project':project,
        'dockerfile':dockerfile.relative_to(root).as_posix(),
        'expected_sha256':server.digest(SMOKE_DOCKERFILE),
        'context':folder.relative_to(root).as_posix(),'run_network':False})
    rid=got['id']
    try:
        assert got['status']=='awaiting_approval',got
        status=await call('get_docker_build_status',{'request_id':rid})
        assert status['request']['status']=='awaiting_approval',status
        print('PASS real local MCP Docker request and status')
        approve=approve_exact_smoke if approve_smoke else runpy.run_path(str(Path(__file__).with_name('local-docker-build.py')))['approve']
        # The same local-only approval gate as the regular build helper.
        result=server.execute_local_docker_build(rid,approve)
        status=await call('get_docker_build_status',{'request_id':rid})
        assert result['status']==status['request']['status'],status
        if result['status']=='cancelled':
            print('CANCELLED: approval was not granted; no Docker process started.',file=sys.stderr)
            return False
        if result['status']!='succeeded':
            print('Docker result: '+json.dumps({k:result.get(k) for k in ('id','status','exit_code','log_bytes','error')},ensure_ascii=False))
            local=server.get_docker_build_status(rid,limit=65536)
            output=local['output'] or status['output']
            print(output[-8000:] if output else 'Docker produced no stdout/stderr; inspect daemon journal for this build.')
            return False
        print('PASS real Docker image build:',result['tag'])
        print('The uniquely tagged test image remains local; remove it if desired:',result['tag'])
        return True
    finally:
        close_pending_request(rid)


async def main(args):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    root=server.project_root(args.project)
    if not (root/'.git').is_dir() or (root/'.git').is_symlink():
        raise RuntimeError('Select a normal local Git project')
    async with asyncio.timeout(2400 if args.docker else 90):
        async with streamablehttp_client('http://127.0.0.1:8769/mcp') as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                async def call(name,arguments):
                    response=await session.call_tool(name,arguments)
                    if response.isError:
                        raise RuntimeError(f'{name}: {response.content}')
                    value=response.structuredContent
                    if value is None: value=json.loads(response.content[0].text)
                    if isinstance(value,dict) and set(value)=={'result'}:value=value['result']
                    return value
                info=await call('server_info',{})
                assert info['version'] in ('0.5.0','0.5.1','0.6.0','0.6.1','0.7.0','0.8.0','0.9.0','0.9.1','0.9.2','0.10.0','0.11.0','0.11.1','0.11.2'),info
                with tempfile.TemporaryDirectory(prefix='harness-smoke-',dir=root) as tmp:
                    folder=Path(tmp)
                    await check_git(call,args.project,root,folder)
                    # Docker context contains only synthetic test files.
                    if args.docker:
                        context=folder/'docker-context'
                        context.mkdir()
                        try:
                            if not await check_docker(call,args.project,root,context,args.approve_smoke):
                                print('FAIL: Docker smoke did not complete; see status above.',file=sys.stderr)
                                return 1
                        except server.DockerPreflightError as exc:
                            print('FAIL: '+str(exc),file=sys.stderr)
                            return 1
                print('SUCCESS: LOCAL OPERATIONS')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',default='WSL-Dev-Harness')
    parser.add_argument('--docker',action='store_true',help='Also request and interactively approve a tiny local Docker build')
    parser.add_argument('--docker-status',metavar='REQUEST_ID',help='Read an existing local Docker request; never runs a build')
    parser.add_argument('--approve-smoke',action='store_true',help='Explicitly approve ONLY the fixed synthetic two-file Docker smoke context; no general build approval')
    args=parser.parse_args()
    server.recover_projects()
    if args.approve_smoke and not args.docker: parser.error('--approve-smoke requires --docker')
    if args.docker_status:
        if args.docker: parser.error('--docker-status cannot be combined with --docker')
        record=server.get_docker_build_status(args.docker_status,limit=65536)
        print(json.dumps(record['request'],indent=2,ensure_ascii=False))
        print('Recorded Docker output:')
        print(record['output'] or '(empty)')
        sys.exit(0)
    sys.exit(asyncio.run(main(args)))
