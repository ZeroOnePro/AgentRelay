import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server as s

class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.workspace=root/'workspace'; self.workspace.mkdir()
        self.p=self.workspace/'demo'; self.p.mkdir()
        self.state=root/'state'
        self.patches=[patch.object(s,'ROOT',self.workspace),patch.object(s,'STATE',self.state),patch.object(s,'PROJECTS',('demo',))]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def test_project_list(self):
        self.assertEqual(s.list_projects(),['demo'])
    def test_write_conflict(self):
        info=s.write_file('demo','a.py','one','NEW')
        self.assertEqual(s.read_file('demo','a.py')['text'],'one')
        with self.assertRaises(ValueError):s.write_file('demo','a.py','two','NEW')
        s.write_file('demo','a.py','two',info['sha256'])
        self.assertEqual(s.read_file('demo','a.py')['text'],'two')
    def test_traversal(self):
        for p in ['../state/x','/etc/passwd','.git/config','.env.local','id_rsa','a.pem']:
            with self.subTest(p=p),self.assertRaises(ValueError):s.path_for('demo',p,missing=True)
    def test_symlinks(self):
        (self.p/'link').symlink_to('/etc/passwd')
        with self.assertRaises(ValueError):s.read_file('demo','link')
        self.assertEqual(s.list_files('demo'),[])
    def test_snapshot(self):
        (self.p/'main.py').write_text('print(1)')
        (self.p/'.env').write_text('secret')
        (self.p/'link').symlink_to('/etc/passwd')
        out=self.state/'copy'; self.state.mkdir()
        s.snapshot(self.p,out)
        self.assertEqual(sorted(p.name for p in out.iterdir()),['main.py'])
    def test_no_sandbox_no_command(self):
        with patch.object(s.shutil,'which',return_value=None),self.assertRaises(ValueError):s.run_command('demo',['echo','test'])
    def test_hardlinks(self):
        (self.p/'a').write_text('test'); os.link(self.p/'a',self.p/'b')
        with self.assertRaises(ValueError):s.read_file('demo','a')

    def test_snapshot_explicit_exclude(self):
        (self.p/'build').mkdir(); (self.p/'build'/'large.ipa').write_bytes(b'build')
        (self.p/'main.py').write_text('source')
        self.state.mkdir(); out=self.state/'copy'
        s.snapshot(self.p,out,['build'])
        self.assertEqual(sorted(x.name for x in out.iterdir()),['main.py'])
    def test_delete_sha_guard(self):
        info=s.write_file('demo','a.py','one','NEW')
        with self.assertRaises(ValueError):s.delete_file('demo','a.py','bad')
        self.assertTrue((self.p/'a.py').exists())
        s.delete_file('demo','a.py',info['sha256'])
        self.assertFalse((self.p/'a.py').exists())
    def test_move_no_overwrite(self):
        info=s.write_file('demo','a.py','one','NEW')
        s.write_file('demo','b.py','two','NEW')
        with self.assertRaises(ValueError):s.move_file('demo','a.py','b.py',info['sha256'])
        s.move_file('demo','a.py','c.py',info['sha256'])
        self.assertEqual(s.read_file('demo','c.py')['text'],'one')
        self.assertFalse((self.p/'a.py').exists())
    def test_cancel_queued(self):
        import threading
        with patch.object(s,'JOBS',{'a':{'id':'a','status':'queued'}}),patch.object(s,'CANCEL',{'a':threading.Event()}):
            self.assertTrue(s.cancel_job('a')['cancellation_requested'])
            self.assertTrue(s.CANCEL['a'].is_set())
    def test_artifact_export_sha_and_no_overwrite(self):
        work=self.state/'jobs'/'a'/'work';work.mkdir(parents=True)
        (work/'output.ipa').write_bytes(b'build')
        dest=self.state/'export';dest.mkdir()
        with patch.object(s,'JOBS',{'a':{'id':'a','status':'succeeded'}}),patch.object(s,'CONFIG',{'export_directory':str(dest)}):
            info=s.inspect_artifact('a','output.ipa')
            with self.assertRaises(ValueError):s.export_artifact('a','output.ipa','game.ipa','bad')
            self.assertFalse((dest/'game.ipa').exists())
            s.export_artifact('a','output.ipa','game.ipa',info['sha256'])
            self.assertEqual((dest/'game.ipa').read_bytes(),b'build')
            with self.assertRaises(ValueError):s.export_artifact('a','output.ipa','game.ipa',info['sha256'])
            with self.assertRaises(ValueError):s.export_artifact('a','output.ipa','../game.ipa',info['sha256'])
    def test_artifact_symlink_and_failed_job(self):
        work=self.state/'jobs'/'a'/'work';work.mkdir(parents=True)
        (work/'output.ipa').symlink_to('/etc/passwd')
        with patch.object(s,'JOBS',{'a':{'id':'a','status':'succeeded'}}):
            with self.assertRaises(ValueError):s.inspect_artifact('a','output.ipa')
        with patch.object(s,'JOBS',{'a':{'id':'a','status':'failed'}}):
            with self.assertRaises(ValueError):s.inspect_artifact('a','output.ipa')
    def test_capacity(self):
        self.assertGreaterEqual(s.worker_capacity(),1)
        self.assertLessEqual(s.worker_capacity(),32)

if __name__=='__main__':unittest.main()
