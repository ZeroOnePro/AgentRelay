import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

import server as s
import codex_controller

class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.projects=self.root/'projects'; self.projects.mkdir()
        self.state=self.root/'state'; self.state.mkdir(mode=0o700)
        self.project=self.projects/'Demo'; self.project.mkdir()
        (self.project/'app.py').write_text('value = 1\n')
        subprocess.run(['git','init','-q',str(self.project)],check=True)
        subprocess.run(['git','-C',str(self.project),'add','app.py'],check=True)
        subprocess.run(['git','-C',str(self.project),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','initial'],check=True)
        self.launcher=self.root/'launcher'
        self.launcher.write_text('#!/usr/bin/python3\nimport sys,json,pathlib\nw=pathlib.Path(sys.argv[1])\n(w/"app.py").write_text("value = 2\\n")\nprint(json.dumps({"type":"thread.started","thread_id":"12345678-1234-4234-8234-123456789abc"}))\nprint(json.dumps({"type":"turn.completed"}))\n')
        self.launcher.chmod(0o700)
        cfg={'codex_backend':{'enabled':True,'launcher':str(self.launcher),'launcher_sha256':hashlib.sha256(self.launcher.read_bytes()).hexdigest()}}
        self.jobs={}
        for name,value in {'ROOT':self.projects,'STATE':self.state,'CONFIG':cfg,'PROJECT_CONFIG':{'Demo':{}},'AGENT_THREADS':{},'WORKFLOW_THREADS':{},'MODEL_UPDATING':False}.items():
            m=patch.object(s,name,value); m.start(); self.addCleanup(m.stop)
        for name,value in {'agent_policy':lambda _: {'provider':'ollama','model':'qwen-test','allow_source_writes':True},'model_installed':lambda:{'qwen-test':{'digest':'abc'}},'project_names':lambda:['Demo'],'_codex_acceptance_job':self.accept,'get_job_status':lambda jid:self.jobs[jid]}.items():
            m=patch.object(s,name,side_effect=value);m.start();self.addCleanup(m.stop)
        self.controller=s.CODEX
        self.addCleanup(self.join)
    def join(self):
        for t in list(s.AGENT_THREADS.values()):t.join(10)
    def accept(self,project,argv,w,h,owner,timeout):
        assert codex_controller.tree_hash(w)==h
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'work';s.snapshot(w,target)
            assert codex_controller.tree_hash(target)==h
            r=subprocess.run(argv,cwd=target,timeout=timeout,capture_output=True)
        jid=uuid.uuid4().hex
        self.jobs[jid]={'id':jid,'project':project,'status':'succeeded' if r.returncode==0 else 'failed','exit_code':r.returncode,'candidate_owner':owner,'candidate_sha256':h}
        return self.jobs[jid]
    def order(self,expect=2):
        b=self.controller.baseline('Demo')
        return dict(goal='Set value to 2',**b,write_paths={'app.py':hashlib.sha256((self.project/'app.py').read_bytes()).hexdigest()},steps=['Edit value'],interfaces=['Preserve module'],prohibited=['Other files'],edge_cases=['No extra changes'],acceptance=[{'argv':['python3','-c',f'assert open("app.py").read()=="value = {expect}\\n"'],'expected':'exit 0'}],required_outputs=['app.py'],escalation=['Stop on conflicts'],evidence=['Review exact candidate'])
    def run_order(self,order):
        r=self.controller.start('Demo',order,60)
        self.join()
        return s.agent_status(r['id'])
    def test_review_apply_cleanup(self):
        r=self.run_order(self.order())
        self.assertEqual(r['status'],'review_pending',r)
        self.assertEqual((self.project/'app.py').read_text(),'value = 1\n')
        self.assertEqual(self.controller.candidate_file(r['id'],'app.py')['text'],'value = 2\n')
        done=self.controller.approve(r['id'],r['candidate_sha256'],'Reviewed exact file and acceptance')
        self.assertEqual(done['status'],'succeeded')
        self.assertEqual((self.project/'app.py').read_text(),'value = 2\n')
        self.assertEqual(done['cleanup']['state'],'cleaned')
        self.assertFalse((self.controller.root()/r['id']/'work').exists())
        self.assertTrue((self.controller.root()/r['id']/'session').is_dir())
    def test_failed_acceptance_retains_workspace(self):
        r=self.run_order(self.order(3))
        self.assertEqual(r['status'],'blocked',r)
        self.assertEqual((self.project/'app.py').read_text(),'value = 1\n')
        self.assertEqual(self.controller.cleanup(r['id'])['state'],'retained')
        self.assertEqual(self.controller.cleanup(r['id'],True)['state'],'cleaned')
    def test_native_executable_task_waits_for_review_and_checks_all_jobs(self):
        order=self.order()
        order['acceptance'].append({'argv':['python3','-c','assert open("app.py").read()=="value = 2\\n"'],'expected':'second independent test exits 0'})
        args=dict(project='Demo',goal=order['goal'],idempotency_key='native-task',runner='agent',codex_order=order)
        t=s.execute_task(**args)
        self.assertEqual(s.execute_task(**args)['id'],t['id'])
        s.execution_tick(t['id']);self.join();s.execution_tick(t['id'])
        task=s.get_task(t['id']);e=task['execution']
        self.assertEqual(e['state'],'REVIEW_PENDING',e)
        aid=e['agent_id'];r=s.agent_status(aid)
        self.assertEqual(r['execution_task_id'],t['id'])
        self.assertEqual((self.project/'app.py').read_text(),'value = 1\n')
        self.assertIn(t['id'],[x.get('task_id') for x in s.supervisor_inbox('Demo')['items']])
        s.execution_tick(t['id'])
        self.assertEqual(s.get_task(t['id'])['execution']['agent_id'],aid)
        self.controller.approve(aid,r['candidate_sha256'],'Independent GPT test review')
        s.execution_tick(t['id'])
        done=s.get_task(t['id'])
        self.assertEqual(done['execution']['state'],'SUCCEEDED',done)
        self.assertEqual(set(done['execution']['acceptance_evidence']),{'acceptance_1','acceptance'})
        self.assertEqual(set(done['steps'][0]['job_ids']),set(r['jobs']))

    def test_native_task_failure_waits_for_correction_not_replay(self):
        order=self.order(3)
        t=s.execute_task('Demo',order['goal'],'native-failure','agent',codex_order=order)
        s.execution_tick(t['id']);self.join();s.execution_tick(t['id'])
        e=s.get_task(t['id'])['execution']
        self.assertEqual(e['state'],'CORRECTION_PENDING',e)
        aid=e['agent_id']
        with self.assertRaisesRegex(ValueError,'corrective agent.resume'):
            s.resume_task_execution(t['id'])
        self.assertEqual(s.cancel_task_execution(t['id'])['execution']['state'],'CANCELLED')
        self.assertEqual(s.agent_status(aid)['status'],'cancelled')
        self.assertEqual(self.controller.cleanup(aid,True)['state'],'cleaned')
        self.assertEqual((self.project/'app.py').read_text(),'value = 1\n')

    def test_native_task_requires_exact_order(self):
        with self.assertRaisesRegex(ValueError,'structured work order'):
            s.execute_task('Demo','Legacy request','legacy','agent',acceptance=[['true']])
        order=self.order()
        with self.assertRaisesRegex(ValueError,'Goal differs'):
            s.execute_task('Demo','Different goal','bad','agent',codex_order=order)
        with self.assertRaisesRegex(ValueError,'Acceptance differs'):
            s.execute_task('Demo',order['goal'],'bad-check','agent',acceptance=[['false']],codex_order=order)
        self.assertEqual(len(list(s.execution_records('Demo'))),0)

    def test_native_supervisor_submit_structured_order(self):
        order=self.order()
        args=dict(project='Demo',goal=order['goal'],acceptance=[x['argv'] for x in order['acceptance']],write_paths=['app.py'])
        self.assertIsNone(s.supervisor_submit(**args)['agent'])
        r=s.supervisor_submit(**args,codex_order=order)['agent']
        self.join()
        self.assertEqual(s.agent_status(r['id'])['status'],'review_pending')
        self.controller.cancel(r['id'])
        self.assertEqual(self.controller.cleanup(r['id'],True)['state'],'cleaned')

    def set_launcher(self, body):
        self.launcher.write_text("#!/usr/bin/python3\n" + body)
        s.CONFIG["codex_backend"]["launcher_sha256"] = hashlib.sha256(self.launcher.read_bytes()).hexdigest()

    def test_context_checkpoint_resumes_exact_session_and_runs_acceptance(self):
        self.set_launcher(r"""
import json
from pathlib import Path
import sys
sid = "12345678-1234-4234-8234-123456789abc"
work = Path(sys.argv[1])
print(json.dumps({"type": "thread.started", "thread_id": sid}))
if "resume" not in sys.argv:
    (work / "app.py").write_text("value = 2\n")
    print(json.dumps({"type": "item.completed", "item": {"id": "edit", "type": "file_change"}}))
    print(json.dumps({"type": "turn.failed", "error": {"message": "Context window exceeded"}}))
    sys.exit(1)
assert sys.argv[-3:-1] == ["resume", sid]
assert "finish only remaining requirements" in sys.stdin.read()
assert (work / "app.py").read_text() == "value = 2\n"
print(json.dumps({"type": "turn.completed"}))
""")
        r = self.run_order(self.order())
        self.assertEqual(r["status"], "review_pending", r)
        self.assertEqual(len(r["checkpoints"]), 1)
        checkpoint = r["checkpoints"][0]
        self.assertEqual(checkpoint["session_id"], r["session_id"])
        self.assertEqual(checkpoint["reason"], "context_exhausted")
        self.assertEqual(checkpoint["progress_events"], 1)
        self.assertTrue((self.controller.root()/r["id"]/"session"/checkpoint["log"]).is_file())
        self.assertEqual(len(r["test_evidence"]), 1)
        self.assertEqual((self.project/"app.py").read_text(), "value = 1\n")

    def test_terminal_repeated_failure_switches_strategy(self):
        self.set_launcher(r"""
import json
from pathlib import Path
import sys
sid = "12345678-1234-4234-8234-123456789abc"
print(json.dumps({"type": "thread.started", "thread_id": sid}))
if "resume" not in sys.argv:
    for i, command in enumerate(("build", "compile", "check")):
        item = {"id": str(i), "type": "command_execution", "command": command, "exit_code": 1,
                "status": "failed", "aggregated_output": "Same deterministic failure"}
        print(json.dumps({"type": "item.completed", "item": item}))
    print(json.dumps({"type": "turn.failed", "error": {"message": "Worker stopped"}}))
    sys.exit(1)
assert "materially different approach" in sys.stdin.read()
(Path(sys.argv[1]) / "app.py").write_text("value = 2\n")
print(json.dumps({"type": "turn.completed"}))
""")
        r = self.run_order(self.order())
        self.assertEqual(r["status"], "review_pending", r)
        self.assertEqual([x["reason"] for x in r["checkpoints"]], ["repeated_failure"])
        self.assertEqual(len(r["jobs"]), 1)

    def test_context_failure_without_further_progress_stops_after_one_resume(self):
        self.set_launcher("""
import json
import sys
print(json.dumps({"type": "thread.started", "thread_id": "12345678-1234-4234-8234-123456789abc"}))
print(json.dumps({"type": "turn.failed", "error": {"message": "Context length exceeded"}}))
sys.exit(1)
""")
        r = self.run_order(self.order())
        self.assertEqual(r["status"], "blocked", r)
        self.assertEqual(r["runtime_result"]["status"], "context_exhausted")
        self.assertEqual(len(r["checkpoints"]), 1)
        self.assertEqual(r["jobs"], [])

    def test_deterministic_acceptance_and_corrective_strategy_are_not_repeated(self):
        r = self.run_order(self.order(3))
        self.assertEqual(r["status"], "blocked")
        self.controller.resume(r["id"], "Try the other strategy", 60)
        self.join()
        corrected = s.agent_status(r["id"])
        self.assertEqual(corrected["jobs"], r["jobs"])
        self.assertIn("Unchanged candidate", corrected["summary"])
        with self.assertRaisesRegex(ValueError, "strategy already attempted"):
            self.controller.resume(r["id"], " Try  the other strategy ", 60)

    def test_stale_review_denied(self):
        r=self.run_order(self.order())
        self.assertEqual(r['status'],'review_pending',r)
        (self.project/'app.py').write_text('value = 9\n')
        with self.assertRaisesRegex(ValueError,'Live source drift'):self.controller.approve(r['id'],r['candidate_sha256'],'Reviewed')
        self.assertEqual((self.project/'app.py').read_text(),'value = 9\n')
    def test_out_of_scope_denied(self):
        order=self.order()
        self.launcher.write_text(self.launcher.read_text().replace('print(json.dumps({"type":"turn.completed"}))','(w/"extra.py").write_text("extra")\nprint(json.dumps({"type":"turn.completed"}))'))
        s.CONFIG['codex_backend']['launcher_sha256']=hashlib.sha256(self.launcher.read_bytes()).hexdigest()
        r=self.run_order(order)
        self.assertEqual(r['status'],'blocked',r)
        self.assertIn('Out-of-scope',r['summary'])
        self.assertFalse((self.project/'extra.py').exists())
    def test_stale_candidate_denied(self):
        r=self.run_order(self.order())
        self.assertEqual(r['status'],'review_pending',r)
        (self.controller.root()/r['id']/'work'/'app.py').write_text('value = 7\n')
        with self.assertRaises(ValueError):self.controller.approve(r['id'],r['candidate_sha256'],'Reviewed')
        self.assertEqual((self.project/'app.py').read_text(),'value = 1\n')


class NativeModelRotationTests(unittest.TestCase):
    def test_registry_native_promotion_rollback_and_scheduler_claim(self):
        from unittest.mock import MagicMock
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            active={"name":"qwen:codex-ctx32k-"+"a"*16,"digest":"a"*64,"size":1000}
            source={"name":"devstral:latest","digest":"b"*64,"size":1100}
            candidate={"name":"devstral:codex-ctx32k-"+"b"*16,"digest":"c"*64,"size":1100}
            installed={x["name"]:x for x in (active,source,candidate)}
            cfg={'codex_backend':{'enabled':True},'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'model_digest':active['digest'],'num_ctx':32768,'auto_update':{'enabled':True,'native_rotation':True,'auto_promote':True}}}
            names=[x[0] for x in s.MODEL_BENCH_CASES]
            base={'version':'native-v1','passed':names,'total':len(names),'calls':len(names)+2,'resume':True,'seconds':100}
            with patch.object(s,'STATE',Path(d)),patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{}),patch.object(s,'WORKFLOW_THREADS',{}),patch.object(s,'JOBS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value=installed),patch.object(s,'model_api',return_value={}),patch.object(s,'model_manifest',return_value=source),patch.object(s,'model_resources',return_value=True),patch.object(s.CODEX,'verify_context',return_value={}),patch.object(s.CODEX,'managed_alias',return_value=candidate),patch.object(s.CODEX,'native_benchmark',side_effect=[base,{**base,'seconds':79}]):
                claim=s.model_update_claim(source['name'])
                self.assertTrue(s.MODEL_UPDATING)
                with self.assertRaises(ValueError):s.model_update_claim(source['name'])
                s.model_update_execute(*claim,source['name'])
                self.assertFalse(s.MODEL_UPDATING)
                self.assertEqual(s.model_status()['active']['digest'],candidate['digest'])
                self.assertEqual(s.model_status()['previous']['digest'],active['digest'])
                for _ in range(3):s.model_runtime_result({'provider':'ollama','model_digest':candidate['digest']},False)
                self.assertEqual(s.model_status()['active']['digest'],active['digest'])
                self.assertFalse(s.model_registry()['rollback_armed'])

    def test_native_rotation_regression_retains_baseline(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            active={"name":"qwen:codex-ctx32k-"+"a"*16,"digest":"a"*64,"size":1000}
            source={"name":"devstral:latest","digest":"b"*64,"size":1100}
            candidate={"name":"devstral:codex-ctx32k-"+"b"*16,"digest":"c"*64,"size":1100}
            installed={x["name"]:x for x in (active,source,candidate)}
            cfg={'codex_backend':{'enabled':True},'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'model_digest':active['digest'],'num_ctx':32768,'auto_update':{'enabled':True,'native_rotation':True,'auto_promote':True}}}
            names=[x[0] for x in s.MODEL_BENCH_CASES]
            base={'version':'native-v1','passed':names,'total':len(names),'calls':len(names)+2,'resume':True,'seconds':100}
            with patch.object(s,'STATE',Path(d)),patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{'running':True}),patch.object(s,'WORKFLOW_THREADS',{}),patch.object(s,'JOBS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value=installed),patch.object(s,'model_api',return_value={}),patch.object(s,'model_manifest',return_value=source),patch.object(s,'model_resources',return_value=True),patch.object(s.CODEX,'verify_context',return_value={}),patch.object(s.CODEX,'managed_alias',return_value=candidate),patch.object(s.CODEX,'native_benchmark',side_effect=[base,{**base,'passed':names[:-1],'seconds':20}]),patch.object(s.CODEX,'discard_rejected') as discard:
                self.assertIsNone(s.model_update_claim())
                s.AGENT_THREADS.clear()
                claim=s.model_update_claim(source['name'])
                s.model_update_execute(*claim,source['name'])
                self.assertEqual(s.model_status()['active']['digest'],active['digest'])
                self.assertIsNone(s.model_status()['previous'])
                discard.assert_called_once()

    def test_quality_first_and_speed_gate(self):
        b={"version":"native-v1","passed":list("abcdefgh"),"total":8,"calls":10,"resume":True,"seconds":100}
        better={**b,"seconds":79}
        self.assertTrue(codex_controller.Controller.native_better(b,better))
        self.assertFalse(codex_controller.Controller.native_better(b,{**b,"seconds":81}))
        self.assertFalse(codex_controller.Controller.native_better(b,{**better,"resume":False}))
        self.assertFalse(codex_controller.Controller.native_better(b,{**better,"passed":list("abcdefg")}))
        self.assertFalse(codex_controller.Controller.native_better(b,{**better,"calls":9}))
        self.assertTrue(codex_controller.Controller.native_better({**b,"passed":list("abcdefg")},{**b,"seconds":140}))
    def test_retirement_requires_stabilization_and_no_refs(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            pin={"name":"qwen:old","digest":"a"*64}
            active={"name":"qwen:new","digest":"b"*64}
            server=SimpleNamespace(STATE=Path(d),model_registry_save=MagicMock(),model_installed=MagicMock(return_value={pin["name"]:pin}))
            controller=codex_controller.Controller(server)
            r={"active":active,"previous":{**pin,"managed_tags":[pin]},"native_owned":{pin["name"]:pin["digest"]},"native_approved_ids":["one","two","three"],"promoted_at":time.time()-8*86400}
            with patch.object(controller,"rotation_idle",return_value=True),patch.object(controller,"retirement_references",return_value=True),patch.object(controller,"ollama_cli") as remove:
                self.assertFalse(controller.retire_previous(r,{"retire_previous":True}))
                remove.assert_not_called()
            r["promoted_at"]=time.time()
            with patch.object(controller,"rotation_idle",return_value=True),patch.object(controller,"retirement_references",return_value=False),patch.object(controller,"ollama_cli") as remove:
                self.assertFalse(controller.retire_previous(r,{"retire_previous":True}))
                remove.assert_not_called()
            r["promoted_at"]=time.time()-8*86400
            r["native_approved_ids"]=["one","two"]
            with patch.object(controller,"rotation_idle",return_value=True),patch.object(controller,"retirement_references",return_value=False),patch.object(controller,"ollama_cli") as remove:
                self.assertFalse(controller.retire_previous(r,{"retire_previous":True}))
                remove.assert_not_called()
    def test_retirement_exact_owned_digest_only(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            pin={"name":"qwen:old","digest":"a"*64}
            active={"name":"qwen:new","digest":"b"*64}
            installed={pin["name"]:pin}
            server=SimpleNamespace(STATE=Path(d),model_registry_save=MagicMock(),model_installed=lambda:dict(installed))
            controller=codex_controller.Controller(server)
            r={"active":active,"previous":{**pin,"managed_tags":[pin]},"native_owned":{pin["name"]:"c"*64},"native_approved_ids":["one","two","three"],"promoted_at":time.time()-8*86400}
            with patch.object(controller,"rotation_idle",return_value=True),patch.object(controller,"retirement_references",return_value=False),patch.object(controller,"ollama_cli") as remove:
                with self.assertRaises(ValueError):controller.retire_previous(r,{"retire_previous":True})
                remove.assert_not_called()
            r["native_owned"][pin["name"]]=pin["digest"]
            with patch.object(controller,"rotation_idle",return_value=True),patch.object(controller,"retirement_references",return_value=False),patch.object(controller,"ollama_cli",side_effect=lambda args,timeout:installed.pop(args[1])) as remove:
                self.assertTrue(controller.retire_previous(r,{"retire_previous":True}))
                remove.assert_called_once_with(["rm",pin["name"]],timeout=120)
                self.assertIsNone(r["previous"])
                self.assertEqual(r["retired"]["names"],[pin["name"]])


class ScopedProviderTests(unittest.TestCase):
    setUp = ControllerTests.setUp
    join = ControllerTests.join
    accept = ControllerTests.accept
    order = ControllerTests.order
    set_launcher = ControllerTests.set_launcher
    # Keep these independent of optional browser/runtime libraries.
    def direct(self, response):
        s.CONFIG["execution_providers"] = {"ollama": {"enabled": True}}
        with patch.object(s, "model_api", return_value={"done": True, "response": json.dumps(response)}) as api:
            order = self.order()
            r = self.controller.start("Demo", order, 60, provider="ollama")
            self.join()
            result = s.agent_status(r["id"])
            self.assertEqual(api.call_args.args[0], "/api/generate")
            self.assertEqual(api.call_args.args[1]["model"], "qwen-test")
            return result

    def test_direct_ollama_uses_same_candidate_and_approval(self):
        changes = {"changes": [{"path": "app.py", "before": self.order()["write_paths"]["app.py"], "text": "value = 2\n"}]}
        r = self.direct(changes)
        self.assertEqual(r["status"], "review_pending", r)
        self.assertEqual(r["backend"], "ollama")
        self.assertEqual((self.project/"app.py").read_text(), "value = 1\n")
        self.assertEqual(self.controller.candidate_file(r["id"], "app.py")["text"], "value = 2\n")
        self.assertEqual(self.controller.approve(r["id"], r["candidate_sha256"], "Reviewed actual candidate")["status"], "succeeded")

    def test_direct_ollama_rejects_out_of_scope_and_stale_hash(self):
        for path, before in (("outside.py", "NEW"), ("app.py", "0"*64)):
            r = self.direct({"changes": [{"path": path, "before": before, "text": "value = 2\n"}]})
            self.assertEqual(r["status"], "blocked", r)
            self.assertEqual(r["jobs"], [])
            self.assertEqual((self.project/"app.py").read_text(), "value = 1\n")
            self.assertFalse((self.project/"outside.py").exists())

    def test_claude_requires_local_grant_and_runs_pinned_adapter(self):
        self.assertFalse(self.controller.provider_readiness("Demo", "claude_code")["ready"])
        self.set_launcher("""
import json, sys
assert sys.argv[1:] == ["--model", "approved-claude"]
request = json.load(sys.stdin)
f = request["files"][0]
print(json.dumps({"changes":[{"path":f["path"],"before":f["sha256"],"text":"value = 2\\n"}]}))
""")
        s.CONFIG["execution_providers"] = {"claude_code": {"enabled": True, "projects": ["Demo"],
            "launcher": str(self.launcher), "launcher_sha256": hashlib.sha256(self.launcher.read_bytes()).hexdigest(),
            "model": "approved-claude", "allow_source_writes": True}}
        order = self.order()
        r = self.controller.start("Demo", order, 60, provider="claude_code")
        self.join()
        r = s.agent_status(r["id"])
        self.assertEqual(r["status"], "review_pending", r)
        self.assertEqual(r["backend"], "claude_code")
        self.assertEqual(self.controller.approve(r["id"], r["candidate_sha256"], "Reviewed candidate")["status"], "succeeded")


    def test_parallel_admission_keeps_local_gpu_and_project_exclusive(self):
        s.CONFIG["execution_providers"] = {"max_parallel": 2}
        with patch.object(s, "AGENT_THREADS", {"existing": object()}), patch.object(s, "agent_status",
                return_value={"project": "Demo", "backend": "codex_oss"}):
            with self.assertRaisesRegex(ValueError, "concurrency"):
                self.controller.check_admission("Other", "ollama")
            with self.assertRaisesRegex(ValueError, "concurrency"):
                self.controller.check_admission("Demo", "claude_code")
            self.controller.check_admission("Other", "claude_code")

    def test_auto_review_rejects_stale_hash_then_approves_exact_evidence(self):
        from dashboard_commands import AutoReviewer
        r = self.direct({"changes": [{"path": "app.py", "before": self.order()["write_paths"]["app.py"],
                                     "text": "value = 2\n"}]})
        self.assertEqual(r["status"], "review_pending")
        reviewer = AutoReviewer(s)
        self.assertFalse(reviewer.permitted("Demo"))
        s.CONFIG["dashboard"] = {"auto_review": {"enabled": True, "projects": ["Demo"]}}
        bad = {"decision": "approve", "candidate_sha256": "0"*64, "notes": "review", "correction": ""}
        good = bad | {"candidate_sha256": r["candidate_sha256"]}
        with patch("dashboard_commands.Chat.gpt_generate", return_value=bad):
            reviewer.run(r["id"], r["candidate_sha256"])
        self.assertEqual(s.agent_status(r["id"])["status"], "review_pending")
        self.assertEqual((self.project/"app.py").read_text(), "value = 1\n")
        with patch("dashboard_commands.Chat.gpt_generate", return_value=good) as generate:
            reviewer.run(r["id"], r["candidate_sha256"])
            evidence = generate.call_args.args[2]
            self.assertIn("+value = 2", evidence["diffs"][0]["diff"])
            self.assertEqual(evidence["acceptance"][0]["exit_code"], 0)
        self.assertEqual(s.agent_status(r["id"])["status"], "succeeded")
        self.assertEqual((self.project/"app.py").read_text(), "value = 2\n")
