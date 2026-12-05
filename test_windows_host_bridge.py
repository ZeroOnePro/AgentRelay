import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server as s
from windows_host_jobs import WindowsHostJobs

class WindowsBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.workspace=root/'workspace'; self.workspace.mkdir()
        for name in ('demo','other'):
            (self.workspace/name).mkdir()
        self.state=root/'state'; self.state.mkdir()
        self.spool=root/'spool'; self.spool.mkdir()
        self.desktop=root/'desktop'; self.desktop.mkdir()
        for key,value in [('ROOT',self.workspace),('STATE',self.state),('PROJECTS',('demo','other'))]:
            p=patch.object(s,key,value);p.start();self.addCleanup(p.stop)
        st=self.spool.stat()
        self.policy=self.state/'windows-jobs-policy.json'
        self.policy.write_text(json.dumps({'path':str(self.spool),'identity':[st.st_dev,st.st_ino],'projects':['demo','other']}))
        self.policy.chmod(0o600)
        st=self.desktop.stat()
        p=self.state/'broker-policy.json'
        p.write_text(json.dumps({'roots':{'desktop':{'path':str(self.desktop),'identity':[st.st_dev,st.st_ino],'projects':['demo']}},'git':{}}))
        p.chmod(0o600)

    def test_paged_text_utf16_and_hash(self):
        p=self.desktop/'result.txt'
        p.write_bytes(('한글abc'*200001).encode('utf-16'))
        a=s.host_read_page('demo','desktop','result.txt',limit=5)
        self.assertEqual(a['text'],'한글abc')
        self.assertFalse(a['eof'])
        b=s.host_read_page('demo','desktop','result.txt',a['next_offset'],5,a['sha256'])
        self.assertEqual(b['text'],'한글abc')
        with self.assertRaises(ValueError):s.host_read_page('demo','desktop','result.txt',5)
        p.write_text('changed')
        with self.assertRaises(ValueError):s.host_read_page('demo','desktop','result.txt',5,5,a['sha256'])
        p.write_bytes(b'a\0b')
        with self.assertRaises(ValueError):s.host_read_page('demo','desktop','result.txt')

    def test_opt_in_required(self):
        self.policy.unlink()
        with self.assertRaises(ValueError):s.windows_job_submit('demo','disk_usage')

    def test_no_remote_shell_or_cross_project(self):
        with self.assertRaises(ValueError):s.windows_job_submit('demo','powershell -Command whoami')
        j=s.windows_job_submit('demo','disk_usage')
        with self.assertRaises(ValueError):s.windows_job_status('other',j['id'])
        self.assertEqual(s.windows_job_wait('demo',j['id'],0)['state'],'QUEUED')
        with self.assertRaises(ValueError):s.windows_job_logs('demo',j['id'])

    def test_worker_completion_and_result(self):
        import sys
        j=s.windows_job_submit('demo','disk_usage')
        native=WindowsHostJobs(self.spool)
        with patch.object(native,'_command',return_value=[sys.executable,'-c',"print('완료')"]):
            self.assertEqual(native.serve_once(),1)
            self.assertEqual(native.serve_once(),0)
        r=s.windows_job_wait('demo',j['id'],0)
        self.assertEqual(r['state'],'SUCCEEDED')
        self.assertEqual(r['completion_event']['id'],j['id'])
        self.assertIn('완료',s.windows_job_logs('demo',j['id'])['text'])

    def test_cancel(self):
        j=s.windows_job_submit('demo','task_summary')
        s.windows_job_cancel('demo',j['id'])
        native=WindowsHostJobs(self.spool)
        with patch.object(native,'_command') as cmd:
            native.serve_once()
            cmd.assert_not_called()
        self.assertEqual(s.windows_job_status('demo',j['id'])['state'],'CANCELLED')

    def test_mutation_requires_interactive_local_approval(self):
        j=s.windows_job_submit('demo','remove_usbipd')
        self.assertEqual(j['state'],'APPROVAL_REQUIRED')
        native=WindowsHostJobs(self.spool)
        with patch.object(native,'_command') as cmd:
            self.assertEqual(native.serve_once(),0)
            with self.assertRaises(PermissionError):native.run(j['id'])
            with self.assertRaises(PermissionError):native.run(j['id'],local_approval='bad')
            with self.assertRaises(PermissionError):native.approve_local(j['id'],native.request_digest(j['id']))
            cmd.assert_not_called()
        s.windows_job_cancel('demo',j['id'])
        self.assertEqual(native.serve_once(),1)
        self.assertEqual(s.windows_job_status('demo',j['id'])['state'],'CANCELLED')

    def test_scope_overlap(self):
        p=self.state/'broker-policy.json'; data=json.loads(p.read_text())
        data['roots']['desktop']['path']=str(self.spool)
        p.write_text(json.dumps(data))
        with self.assertRaises(ValueError):s.windows_job_submit('demo','disk_usage')

    def test_discovery(self):
        for name in ('host.read_page','windows.job.submit','windows.job.status','windows.job.wait','windows.job.cancel','windows.job.logs'):
            self.assertIn(name,s.capability_registry())
            s.capability_input_schema(s.capability_registry()[name])

if __name__=='__main__':unittest.main()
