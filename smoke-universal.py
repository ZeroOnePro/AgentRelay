#!/usr/bin/env python3
"""Run a second temporary loopback MCP server; never touch real workspace or services."""
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def integration(port,root):
    async with asyncio.timeout(180):
        async with streamablehttp_client(f'http://127.0.0.1:{port}/mcp') as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                async def call(name,**args):
                    result=await session.call_tool(name,args)
                    if result.isError:raise RuntimeError((name,result.content))
                    v=result.structuredContent
                    if v is None:v=json.loads(result.content[0].text)
                    if isinstance(v,dict) and set(v)=={'result'}:v=v['result']
                    return v
                async def wait(job):
                    for _ in range(10):
                        result=await call('wait_jobs',job_ids=[job['id']],timeout_seconds=8)
                        if result['all_terminal']:
                            if result['jobs'][0]['status']!='succeeded':
                                raise AssertionError((result,await call('get_job_logs',job_id=job['id'])))
                            return result
                    raise TimeoutError(job)
                info=await call('server_info')
                assert info['version']=='0.6.0',info
                assert len((await session.list_tools()).tools)==40
                name='UniversalSmoke'
                created=await call('create_project',name=name,description='Disposable integration project')
                assert created['created'] and (root/name).is_dir()
                task=await call('create_task',project=name,goal='Implement a new feature',steps=['Python tests','JS tests','Web integration'])
                files={'app.py':'def add(a,b):\n    return a+b\n',
                       'test_app.py':'import unittest\nfrom app import add\nclass TestAdd(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(2,3),5)\n',
                       'package.json':json.dumps({'name':'universal-smoke','version':'1.0.0','scripts':{'test':'node test.js'}}),
                       'test.js':"const assert=require('node:assert/strict');assert.equal(2+3,5);console.log('JS_PASS');\n",
                       'index.html':'<h1>UNIVERSAL_WEB_OK</h1>'}
                hashes=[]
                for path,content in files.items():
                    written=await call('write_file',project=name,path=path,text=content,expected_sha256='NEW')
                    hashes.append({'path':path,'expected_sha256':written['sha256']})
                profile=await call('project_profile',project=name)
                assert {p['stack'] for p in profile['stacks']}=={'python','javascript'},profile
                for i,stack in enumerate(('python','javascript')):
                    job=await call('run_project_action',project=name,stack=stack,action='test',timeout_seconds=60)
                    await wait(job)
                    task=await call('update_task',task_id=task['id'],expected_revision=task['revision'],step=i,status='passed',job_ids=[job['id']])
                job=await call('run_web_check',project=name,argv=['python3','-m','http.server','18888','--bind','127.0.0.1'],port=18888,expected_text='UNIVERSAL_WEB_OK',timeout_seconds=45)
                await wait(job)
                task=await call('update_task',task_id=task['id'],expected_revision=task['revision'],step=2,status='passed',job_ids=[job['id']])
                assert all(x['status']=='passed' for x in (await call('get_task',task_id=task['id']))['steps'])
                commit=await call('git_commit_branch',project=name,branch='harness/universal-smoke',expected_head=created['head'],message='Add tested smoke feature',files=hashes)
                assert commit['parent']==created['head'] and not commit['pushed']
                print('PASS new project -> Python and JavaScript feature -> actual isolated tests -> HTTP -> task evidence -> Git commit',flush=True)
                return task['id']


async def verify_recovery(port,task_id):
    async with asyncio.timeout(30):
        async with streamablehttp_client(f'http://127.0.0.1:{port}/mcp') as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                for tool,args in [('project_profile',{'project':'UniversalSmoke'}),('get_task',{'task_id':task_id})]:
                    result=await session.call_tool(tool,args)
                    assert not result.isError,result
    print('PASS temporary server restart: dynamic project and task recovered',flush=True)


def main():
    source=Path(__file__).with_name('server.py')
    with tempfile.TemporaryDirectory(prefix='harness-universal-smoke-') as temp:
        base=Path(temp);root=base/'workspace';root.mkdir()
        config=base/'config.json';config.write_text(json.dumps({'workspace':str(root),'projects':{},'worker_limit':2}))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':temp,'LANG':'C.UTF-8',
             'DEV_HARNESS_CONFIG':str(config),'DEV_HARNESS_STATE':str(base/'state'),'DEV_HARNESS_PORT':str(port)}
        log=base/'server.log'
        def start():
            with log.open('ab') as out:
                return subprocess.Popen([sys.executable,str(source)],env=env,stdout=out,stderr=subprocess.STDOUT,start_new_session=True)
        def stop(proc):
            if proc.poll() is None:
                os.killpg(proc.pid,signal.SIGTERM)
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
        def ready(proc):
            import time
            for _ in range(100):
                if proc.poll() is not None:raise RuntimeError('Temporary MCP server exited')
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.2):return
                except OSError:time.sleep(.1)
            raise TimeoutError('Temporary MCP server did not start')
        proc=start()
        try:
            ready(proc)
            task_id=asyncio.run(integration(port,root))
            stop(proc)
            proc=start();ready(proc)
            asyncio.run(verify_recovery(port,task_id))
        except BaseException:
            print(log.read_text(errors='replace')[-6000:],file=sys.stderr)
            raise
        finally:stop(proc)
    print('SUCCESS: UNIVERSAL MCP INTEGRATION (temporary workspace removed)',flush=True)


if __name__=='__main__':main()
