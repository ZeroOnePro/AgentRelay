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


    def test_search_code(self):
        (self.p/'a.py').write_text('alpha\nneedle beta\n')
        (self.p/'.env').write_text('needle secret')
        (self.p/'binary').write_bytes(b'\0needle')
        got=s.search_code('demo','needle')
        self.assertEqual(got['matches'],[{'path':'a.py','line':2,'text':'needle beta'}])
    def test_batch_preflight(self):
        a=s.write_file('demo','a.py','one','NEW')
        with self.assertRaises(ValueError):
            s.apply_changes('demo',[{'path':'a.py','text':'two','expected_sha256':a['sha256']},{'path':'b.py','text':'bad','expected_sha256':'bad'}])
        self.assertEqual(s.read_file('demo','a.py')['text'],'one')
        self.assertFalse((self.p/'b.py').exists())
    def test_batch_success_and_rollback(self):
        a=s.write_file('demo','a.py','one','NEW')
        b=s.write_file('demo','b.py','two','NEW')
        original=s.write_file
        def fail_second(project,path,text,expected_sha256):
            if path=='b.py' and text=='changed': raise OSError('injected failure')
            return original(project,path,text,expected_sha256)
        changes=[{'path':'a.py','text':'new','expected_sha256':a['sha256']},{'path':'b.py','text':'changed','expected_sha256':b['sha256']}]
        with patch.object(s,'write_file',side_effect=fail_second),self.assertRaises(RuntimeError):
            s.apply_changes('demo',changes)
        self.assertEqual(s.read_file('demo','a.py')['text'],'one')
        self.assertEqual(s.apply_changes('demo',changes)['applied'],2)
        self.assertEqual(s.read_file('demo','b.py')['text'],'changed')
    def test_pipeline_payload_and_weight(self):
        with patch.object(s,'_enqueue',return_value={'id':'test'}) as enqueue:
            s.run_pipeline('demo',[['echo','first'],['echo','second']],45,2)
            args=enqueue.call_args.args
            self.assertEqual(args[0],'demo')
            self.assertEqual(args[2:],(45,2))
            compile(args[1][2],'<pipeline>','exec')
        with self.assertRaises(ValueError): s.run_pipeline('demo',[[]])
    def test_continue_job_guard(self):
        with patch.object(s,'JOBS',{'a':{'id':'a','project':'demo','status':'running'}}):
            with self.assertRaises(ValueError):s.continue_job('a',['echo','test'])
        work=self.state/'jobs'/'a'/'work';work.mkdir(parents=True)
        with patch.object(s,'JOBS',{'a':{'id':'a','project':'demo','status':'failed','exit_code':1}}),patch.object(s,'_enqueue',return_value={'id':'b'}) as enqueue:
            s.continue_job('a',['echo','test'],30,1)
            self.assertEqual(enqueue.call_args.args,('demo',['echo','test'],30,1,'a'))
    def test_job_list(self):
        jobs={'a':{'project':'demo','id':'a','status':'running'},'b':{'project':'other','id':'b','status':'succeeded'}}
        with patch.object(s,'JOBS',jobs):
            self.assertEqual(s.list_jobs('demo')['jobs'],[jobs['a']])
            self.assertEqual(s.list_jobs('demo')['active_jobs'],1)



    def test_java_runtime_disabled(self):
        with patch.object(s,'PROJECT_CONFIG',{}):
            self.assertEqual(s.java_runtime_args('demo'),([],[]))
    def test_java_runtime_mounts(self):
        home=Path(self.tmp.name)/'home'; base=home/'.local/share/wsl-dev-harness-runtime/demo'
        for directory,exe in [('jdk','java'),('gradle','gradle')]:
            (base/directory/'bin').mkdir(parents=True)
            (base/directory/'bin'/exe).write_text('runtime')
        (base/'dependency-cache').mkdir()
        with patch.object(s.Path,'home',return_value=home),patch.object(s,'PROJECT_CONFIG',{'demo':{'java_runtime':True}}):
            mounts,env=s.java_runtime_args('demo')
            self.assertIn('/toolchains/jdk',mounts)
            self.assertIn('GRADLE_RO_DEP_CACHE',env)
            self.assertNotIn(str(home),mounts)
            (base/'dependency-cache').rmdir()
            (base/'dependency-cache').symlink_to(home)
            with self.assertRaises(ValueError):s.java_runtime_args('demo')
    def test_pipeline_stops_on_failure(self):
        import subprocess,sys
        with patch.object(s,'_enqueue',return_value={'id':'test'}) as enqueue:
            s.run_pipeline('demo',[[sys.executable,'-c','print("first")'],[sys.executable,'-c','raise SystemExit(7)'],[sys.executable,'-c','print("unreachable")']])
            argv=enqueue.call_args.args[1]
        result=subprocess.run([sys.executable,*argv[1:]],capture_output=True,text=True)
        self.assertEqual(result.returncode,7)
        self.assertIn('first',result.stdout)
        self.assertNotIn('unreachable',result.stdout)


    def test_persistent_job_recovery(self):
        import uuid
        a=uuid.uuid4().hex;b=uuid.uuid4().hex
        with patch.object(s,'JOBS',{}):
            s.persist_job({'id':a,'project':'demo','status':'succeeded','created_at':1,'exit_code':0,'argv':['secret']})
            s.persist_job({'id':b,'project':'demo','status':'running','created_at':2})
            self.assertEqual(s.recover_jobs(),2)
            self.assertEqual(s.get_job_status(a)['status'],'succeeded')
            self.assertNotIn('argv',s.get_job_status(a))
            self.assertEqual(s.get_job_status(b)['status'],'interrupted')
            self.assertEqual(s.list_jobs()['active_jobs'],0)
    def test_apply_job_changes(self):
        import uuid
        jid=uuid.uuid4().hex
        work=self.state/'jobs'/jid/'work';work.mkdir(parents=True)
        (work/'a.py').write_text('generated')
        old=s.write_file('demo','a.py','original','NEW')
        with patch.object(s,'JOBS',{jid:{'id':jid,'project':'demo','status':'succeeded','exit_code':0}}):
            info=s.read_job_file(jid,'a.py')
            self.assertEqual(info['text'],'generated')
            with self.assertRaises(ValueError):s.apply_job_changes(jid,[{'path':'a.py','job_sha256':'bad','expected_sha256':old['sha256']}])
            with self.assertRaises(ValueError):s.apply_job_changes(jid,[{'path':'a.py','job_sha256':info['sha256'],'expected_sha256':'bad'}])
            self.assertEqual(s.read_file('demo','a.py')['text'],'original')
            s.apply_job_changes(jid,[{'path':'a.py','job_sha256':info['sha256'],'expected_sha256':old['sha256']}])
            self.assertEqual(s.read_file('demo','a.py')['text'],'generated')
            with self.assertRaises(ValueError):s.read_job_file(jid,'../output.log')
    def test_make_directory(self):
        self.assertTrue(s.make_directory('demo','src')['created'])
        self.assertTrue((self.p/'src').is_dir())
        with self.assertRaises(ValueError):s.make_directory('demo','src')
        with self.assertRaises(ValueError):s.make_directory('demo','../escape')
    def test_git_branch_commit_preserves_index(self):
        import subprocess
        def git(*args):
            return subprocess.check_output(['/usr/bin/git','-C',str(self.p),*args],stderr=subprocess.STDOUT,text=True).strip()
        git('init','-b','main')
        git('config','user.name','Test')
        git('config','user.email','test@example.invalid')
        (self.p/'base.txt').write_text('base')
        (self.p/'staged.txt').write_text('base')
        (self.p/'remove.txt').write_text('old')
        git('add','.')
        git('commit','-m','initial')
        head=git('rev-parse','HEAD')
        (self.p/'staged.txt').write_text('user staged change')
        git('add','staged.txt')
        index_before=(self.p/'.git/index').read_bytes()
        info=s.write_file('demo','base.txt','changed',s.digest(b'base'))
        (self.p/'remove.txt').unlink()
        files=[{'path':'base.txt','expected_sha256':info['sha256']},{'path':'remove.txt','action':'delete','expected_sha256':s.digest(b'old')}]
        with self.assertRaises(ValueError):s.git_commit_branch('demo','harness/test','0'*40,'bad',files)
        result=s.git_commit_branch('demo','harness/test',head,'isolated commit',files)
        self.assertEqual(git('rev-parse','HEAD'),head)
        self.assertEqual(git('show','harness/test:base.txt'),'changed')
        self.assertEqual(git('show','harness/test:staged.txt'),'base')
        self.assertNotIn('remove.txt',git('ls-tree','--name-only','harness/test'))
        self.assertEqual((self.p/'.git/index').read_bytes(),index_before)
        self.assertFalse(result['pushed'])
        with self.assertRaises(ValueError):s.git_commit_branch('demo','harness/test',head,'duplicate',files)
        self.assertEqual(git('rev-parse','harness/test'),result['commit'])
        with self.assertRaises(ValueError):s.git_commit_branch('demo','main',head,'unsafe',files)

if __name__=='__main__':unittest.main()
