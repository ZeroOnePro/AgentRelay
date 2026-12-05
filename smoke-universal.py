#!/usr/bin/env python3
"""Run a second temporary loopback MCP server; never touch real workspace or services."""
import asyncio
import base64
import hashlib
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
                async def call(tool,**args):
                    result=await session.call_tool(tool,args)
                    if result.isError:raise RuntimeError((tool,result.content))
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
                assert info['version']=='0.11.30' and info['executable_tasks'] and info['host_operation_broker'] and info['attachment_upload']['enabled'],info
                assert info['agent_limits']=={'max_steps':1000,'max_seconds':86400,'slice_steps':60,'default_steps':240,'default_seconds':7200,'stall_steps':120},info
                assert len((await session.list_tools()).tools)==44
                catalog=await call('capability_catalog')
                assert catalog['contract_version']==1
                assert {'task.execute','task.executions','device.ios.install.lan_start','device.ios.install.lan_readiness','workflow.start','agent.start','agent.report','agent.resume','runtime.prepare','model.status','model.rollback','device.ios.status','device.ios.syslog','device.ios.crashes','device.ios.documents','device.ios.install.start','device.ios.install.status','device.ios.install.readiness','device.ios.install.refresh','gradle.cache.status','gradle.cache.request'} <= {x['name'] for x in catalog['capabilities']}
                async def invoke(capability,**args):return await call('invoke_capability',name=capability,arguments=args)
                name='UniversalSmoke'
                created=await invoke('workspace.create',name=name,description='Disposable integration project')
                assert created['created'] and (root/name).is_dir()
                # Verify the binary receiver over real MCP, in this disposable state only.
                fixture=bytes(range(256))*2048
                expected=hashlib.sha256(fixture).hexdigest()
                upload=await invoke('file.upload.begin',project=name,filename='fixture.bin',size=len(fixture),sha256=expected)
                uid=upload['upload_id']
                chunk=info['attachment_upload']['chunk_bytes']
                for offset in range(0,len(fixture),chunk):
                    encoded=base64.b64encode(fixture[offset:offset+chunk]).decode('ascii')
                    result=await invoke('file.upload.chunk',project=name,upload_id=uid,offset=offset,data_base64=encoded)
                    assert result['received']==min(offset+chunk,len(fixture)),result
                    if offset==0:
                        retry=await invoke('file.upload.chunk',project=name,upload_id=uid,offset=offset,data_base64=encoded)
                        assert retry==result,retry
                receipt=await invoke('file.upload.complete',project=name,upload_id=uid)
                assert receipt['status']=='complete' and receipt['sha256']==expected,receipt
                assert Path(receipt['path']).read_bytes()==fixture
                assert (await invoke('file.upload.status',project=name,upload_id=uid))==receipt
                print('PASS binary attachment via MCP -> resumable chunks -> byte-exact SHA256 verified private file',flush=True)
                for cap in ('device.ios.status','device.ios.install.lan_readiness','gradle.cache.status'):
                    denied=await session.call_tool('invoke_capability',{'name':cap,'arguments':{'project':name}})
                    assert denied.isError, (cap,denied)
                capabilities={x['name'] for x in catalog['capabilities']}
                assert {'host.operation.list','host.operation.submit','host.operation.status','host.operation.logs','host.operation.cancel'} <= capabilities
                assert not {'host.operation.approve','host.operation.install_policy'} & capabilities
                assert (await invoke('host.operation.list',project=name))['operations']==[]
                rejected=await session.call_tool('invoke_capability',{'name':'host.operation.submit','arguments':{'project':name,'operation':'smoke'}})
                assert rejected.isError
                # Local fixture only: emulate an explicitly reviewed policy outside the project.
                executable=Path('/usr/bin/printf').resolve()
                policy={'version':1,'operations':{'smoke':{'project':name,'argv':[str(executable),'HOST_OPERATION_SMOKE\\n'],
                    'cwd':str(root.parent),'pins':{str(executable):hashlib.sha256(executable.read_bytes()).hexdigest()},
                    'timeout':10,'approval':'once','output':'reviewed-text'}}}
                state=root.parent/'state'/'host-operations'
                state.mkdir(mode=0o700,parents=True,exist_ok=True)
                fd=os.open(state/'policy.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'w') as out:json.dump(policy,out)
                assert (await invoke('host.operation.list',project=name))['operations'][0]['operation']=='smoke'
                host=await invoke('host.operation.submit',project=name,operation='smoke')
                for _ in range(40):
                    host=await invoke('host.operation.status',project=name,job_id=host['id'])
                    if host['status'] not in {'queued','running'}:break
                    await asyncio.sleep(.25)
                assert host['status']=='succeeded' and host['exit_code']==0,host
                assert (await invoke('host.operation.logs',project=name,job_id=host['id']))['text']=='HOST_OPERATION_SMOKE\n'
                print('PASS locally approved host recipe -> actual subprocess -> durable MCP result',flush=True)
                # A separate locally pinned fixture fails with only a fixed safe diagnostic.
                fail_script=root.parent/'fail-reviewed.sh'
                fail_script.write_text("#!/bin/sh\nprintf '%s\\n' '{\"status\":\"RELEASE_DOCKER_BUILD_FAILED\",\"production_changed\":false}'\nprintf 'SYNTHETIC_PRIVATE_STDERR' >&2\nexit 7\n")
                fail_script.chmod(0o700)
                policy['operations']['smoke-fail']={'project':name,'argv':[str(fail_script)],
                    'cwd':str(root.parent),'pins':{str(fail_script):hashlib.sha256(fail_script.read_bytes()).hexdigest()},
                    'timeout':10,'approval':'once','output':'reviewed-text'}
                next_policy=state/'policy.next'
                fd=os.open(next_policy,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'w') as out:json.dump(policy,out)
                os.replace(next_policy,state/'policy.json')
                failed=await invoke('host.operation.submit',project=name,operation='smoke-fail')
                for _ in range(40):
                    failed=await invoke('host.operation.status',project=name,job_id=failed['id'])
                    if failed['status'] not in {'queued','running'}:break
                    await asyncio.sleep(.25)
                assert failed['status']=='failed' and failed['exit_code']==7 and failed['diagnostic_code']=='RELEASE_DOCKER_BUILD_FAILED',failed
                failure_log=(await invoke('host.operation.logs',project=name,job_id=failed['id']))['text']
                assert json.loads(failure_log)=={'diagnostic_code':'RELEASE_DOCKER_BUILD_FAILED'},failure_log
                print('PASS bounded host failure diagnostic through MCP; stderr not disclosed',flush=True)

                task=await call('create_task',project=name,goal='Implement a new feature',steps=['Python tests','JS tests','Web integration'])
                files={'app.py':'def add(a,b):\n    return a+b\n',
                       'test_app.py':'import unittest\nfrom app import add\nclass TestAdd(unittest.TestCase):\n    def test_add(self): self.assertEqual(add(2,3),5)\n',
                       'package.json':json.dumps({'name':'universal-smoke','version':'1.0.0','scripts':{'test':'node test.js'}}),
                       'test.js':"const assert=require('assert').strict;assert.equal(2+3,5);console.log('JS_PASS');\n",
                       'index.html':'<h1>UNIVERSAL_WEB_OK</h1>'}
                hashes=[]
                for path,content in files.items():
                    written=await call('write_file',project=name,path=path,text=content,expected_sha256='NEW')
                    hashes.append({'path':path,'expected_sha256':written['sha256']})
                profile=await invoke('workspace.profile',project=name)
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
                workflow=await invoke('workflow.start',project=name,goal='Independent workflow smoke',steps=[{'id':'python','commands':[['python3','-m','unittest','discover']]},{'id':'javascript','commands':[['npm','test']]},{'id':'finish','depends_on':['python','javascript'],'commands':[['python3','-c','print("DAG_PASS")']]}])
                wid=workflow['id']
                for _ in range(100):
                    workflow=await invoke('workflow.status',workflow_id=wid)
                    if workflow['status']!='running':break
                    await asyncio.sleep(.5)
                assert workflow['status']=='succeeded',workflow
                assert all(x['status']=='succeeded' and x['job_id'] for x in workflow['steps']),workflow
                print('PASS stable dispatcher and independent DAG workflow',flush=True)
                spec={'project':name,'goal':'Executable Task MCP round trip','idempotency_key':'release-smoke',
                      'runner':'workflow','acceptance_steps':['verify'],
                      'workflow':[{'id':'verify','commands':[['python3','-m','unittest','discover']]}]}
                executable=await invoke('task.execute',**spec)
                assert (await invoke('task.execute',**spec))['id']==executable['id'],executable
                for _ in range(100):
                    execution=(await invoke('task.status',task_id=executable['id']))['execution']
                    if execution['state'] in {'SUCCEEDED','ESCALATED','BLOCKED','INTERRUPTED','FAILED','CANCELLED'}:break
                    await asyncio.sleep(.5)
                assert execution['state']=='SUCCEEDED',execution
                assert execution['acceptance_evidence']['verify']['exit_code']==0,execution
                assert (await invoke('task.executions',project=name))['tasks'][0]['id']==executable['id']
                print('PASS executable task automatically scheduled and accepted through MCP',flush=True)
                return task['id'],wid,executable['id'],execution['acceptance_evidence'],host['id']


async def verify_recovery(port,ids):
    task_id,wid,executable_id,expected_evidence,host_id=ids
    async with asyncio.timeout(30):
        async with streamablehttp_client(f'http://127.0.0.1:{port}/mcp') as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                for tool,args in [('project_profile',{'project':'UniversalSmoke'}),('get_task',{'task_id':task_id}),('invoke_capability',{'name':'workflow.status','arguments':{'workflow_id':wid}})]:
                    result=await session.call_tool(tool,args)
                    assert not result.isError,result
                result=await session.call_tool('get_task',{'task_id':executable_id})
                assert not result.isError,result
                data=result.structuredContent or json.loads(result.content[0].text)
                data=data.get('result',data)
                assert data['execution']['state']=='SUCCEEDED',data
                assert data['execution']['acceptance_evidence']==expected_evidence,data
                result=await session.call_tool('invoke_capability',{'name':'host.operation.logs','arguments':{'project':'UniversalSmoke','job_id':host_id}})
                assert not result.isError,result
                data=result.structuredContent or json.loads(result.content[0].text)
                assert data.get('result',data)['text']=='HOST_OPERATION_SMOKE\n',data
    print('PASS temporary server restart: project, checklist and executable evidence recovered',flush=True)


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
