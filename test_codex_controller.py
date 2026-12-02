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
        for name,value in {'ROOT':self.projects,'STATE':self.state,'CONFIG':cfg,'PROJECT_CONFIG':{'Demo':{}},'AGENT_THREADS':{},'MODEL_UPDATING':False}.items():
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
