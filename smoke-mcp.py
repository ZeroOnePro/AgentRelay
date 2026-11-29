#!/usr/bin/env python3
"""Local protocol integration smoke test; never writes to original project files."""
import asyncio
import json
import sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    project=sys.argv[1] if len(sys.argv)>1 else "WSL-Dev-Harness"
    async with asyncio.timeout(150):
        async with streamablehttp_client("http://127.0.0.1:8769/mcp") as (r,w,_):
            async with ClientSession(r,w) as session:
                await session.initialize()
                names={t.name for t in (await session.list_tools()).tools}
                async def call(name,arguments):
                    response=await session.call_tool(name,arguments)
                    if response.isError:
                        raise RuntimeError(f"{name}: {response.content}")
                    value=response.structuredContent
                    if value is None:
                        value=json.loads(response.content[0].text)
                    if isinstance(value,dict) and set(value)=={"result"}:
                        value=value["result"]
                    return value
                info=await call("server_info",{})
                assert info["version"]=="0.11.13" and info["executable_tasks"],info
                assert {"run_batch","wait_jobs","run_terminal","terminal_write","terminal_resize","request_docker_build","get_docker_build_status","create_project","project_profile","run_project_action","create_task","get_task","update_task","run_web_check","run_with_dependencies","request_dependency_bundle","get_dependency_bundle_status","request_deployment","get_deployment_status","capability_catalog","invoke_capability"}<=names,names
                ids=[]
                async def wait(ids_to_wait):
                    for _ in range(12):
                        result=await call("wait_jobs",{"job_ids":ids_to_wait,"timeout_seconds":8})
                        if result["all_terminal"]:
                            for job in result["jobs"]:
                                if job["status"]!="succeeded":
                                    logs=await call("get_job_logs",{"job_id":job["id"],"limit":3000})
                                    raise AssertionError((job,logs))
                            return result
                    raise TimeoutError("Jobs did not complete")
                try:
                    batch=await call("run_batch",{"requests":[
                        {"project":project,"argv":["python3","-c","print('BATCH_A')"],"timeout_seconds":30},
                        {"project":project,"argv":["python3","-c","print('BATCH_B')"],"timeout_seconds":30}
                    ]})
                    batch_ids=[j["id"] for j in batch["jobs"]];ids.extend(batch_ids)
                    assert batch["submitted"]==2,batch
                    await wait(batch_ids)
                    for jid,marker in zip(batch_ids,("BATCH_A","BATCH_B")):
                        assert marker in (await call("get_job_logs",{"job_id":jid}))["output"]
                    print("PASS batch and wait")
                    pipeline=await call("run_pipeline",{"project":project,"commands":[
                        ["python3","-c","from pathlib import Path; Path('mcp-v050-smoke.txt').write_text('pipeline')"],
                        ["python3","-c","from pathlib import Path; assert Path('mcp-v050-smoke.txt').read_text()=='pipeline'"]
                    ],"timeout_seconds":30})
                    jid=pipeline["id"];ids.append(jid);await wait([jid])
                    continuation=await call("continue_job",{"job_id":jid,"argv":["python3","-c","from pathlib import Path; p=Path('mcp-v050-smoke.txt'); p.write_text(p.read_text()+'-continued')"],"timeout_seconds":30})
                    cid=continuation["id"];ids.append(cid);await wait([cid])
                    file=await call("read_job_file",{"job_id":cid,"path":"mcp-v050-smoke.txt"})
                    assert file["text"]=="pipeline-continued",file
                    print("PASS pipeline, continuation and job file")
                    terminal=await call("run_terminal",{"project":project,"argv":["python3","-u","-c","import os; print('READY',flush=True); value=input(); print('GOT:'+value,os.get_terminal_size(),flush=True)"],"timeout_seconds":30})
                    tid=terminal["id"];ids.append(tid)
                    for _ in range(50):
                        output=(await call("get_job_logs",{"job_id":tid}))["output"]
                        if "READY" in output:break
                        await asyncio.sleep(.2)
                    else:raise TimeoutError("PTY not ready")
                    await call("terminal_resize",{"job_id":tid,"rows":30,"columns":90})
                    result=await call("terminal_write",{"job_id":tid,"text":"smoke\n"})
                    assert result["remaining"]==0,result
                    await wait([tid])
                    output=(await call("get_job_logs",{"job_id":tid}))["output"]
                    assert "GOT:smoke" in output and "columns=90, lines=30" in output,output
                    print("PASS isolated PTY input, output and resize")
                    print(f"SUCCESS: LOCAL MCP {info['version']}; {len(names)} tools")
                finally:
                    for jid in ids:
                        try:
                            state=await call("get_job_status",{"job_id":jid})
                            if state["status"] in ("queued","running"):
                                await call("cancel_job",{"job_id":jid})
                        except Exception:
                            pass

if __name__=="__main__":
    asyncio.run(main())
