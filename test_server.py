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
    def test_deployed_dependency_worker_uses_installed_server_and_approved_manifest(self):
        (self.p/'package.json').write_text('{}')
        (self.p/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old=s.request_dependency_bundle('demo','npm')
        old.update(status='ready',bundle_revision=1)
        s.write_build_record(s.dependency_folder(old['id']),old)
        request=s.request_dependency_bundle('demo','npm')
        self.assertTrue(s.dependency_auto_authorized(request))
        def fake_prepare(package,lock,output,expected,*,project_name):
            self.assertEqual(project_name,'demo')
            self.assertEqual(s.sha(Path(lock)),expected)
            Path(output).write_bytes(b'fixture')
        with patch.object(s,'prepare_npm_bundle',side_effect=fake_prepare):
            ready=s.approve_dependency_request(request['id'],automatic=True)
        self.assertEqual(ready['status'],'ready')
        self.assertEqual(ready['bundle_revision'],s.NPM_BUNDLE_REVISION)
        (self.p/'package.json').write_text('{"changed":true}')
        new=s.request_dependency_bundle('demo','npm')
        self.assertFalse(s.dependency_auto_authorized(new))
        with self.assertRaises(ValueError):s.approve_dependency_request(new['id'],automatic=True)

    def test_dependency_worker_invokes_only_installed_runtime(self):
        (self.p/'package.json').write_text('{}')
        (self.p/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old=s.request_dependency_bundle('demo','npm')
        old.update(status='ready',bundle_revision=1)
        s.write_build_record(s.dependency_folder(old['id']),old)
        request=s.request_dependency_bundle('demo','npm')
        with patch.object(s.subprocess,'run') as run:
            run.return_value.returncode=0
            s.dependency_prepare_once()
            args=run.call_args.args[0]
            self.assertEqual(Path(args[1]),Path(s.__file__).resolve())
            self.assertEqual(args[2:],['--auto-prepare-dependency-request',request['id']])
        self.assertFalse(s.DEPENDENCY_PREPARING)

    def test_failed_dependency_repair_retries_with_original_approval_and_limit(self):
        (self.p/'package.json').write_text('{}')
        (self.p/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old=s.request_dependency_bundle('demo','npm')
        old.update(status='ready',bundle_revision=1)
        s.write_build_record(s.dependency_folder(old['id']),old)
        previous=s.request_dependency_bundle('demo','npm')
        ids={old['id']}
        for attempt in range(3):
            self.assertNotIn(previous['id'],ids)
            ids.add(previous['id'])
            self.assertEqual(previous['repair_of'],old['id'])
            self.assertTrue(s.dependency_auto_authorized(previous))
            self.assertEqual(s.request_dependency_bundle('demo','npm')['id'],previous['id'])
            with patch.object(s,'prepare_npm_bundle',side_effect=ValueError('fixture failure')):
                with self.assertRaises(ValueError):
                    s.approve_dependency_request(previous['id'],automatic=True)
            failed=s.get_dependency_bundle_status(previous['id'])
            self.assertEqual(failed['status'],'failed')
            if attempt<2:
                previous=s.request_dependency_bundle('demo','npm')
                self.assertEqual(previous['retry_of'],failed['id'])
                self.assertEqual(previous['retry_attempt'],attempt+1)
                self.assertEqual(s.get_dependency_bundle_status(failed['id']),failed)
        with self.assertRaisesRegex(ValueError,'retry limit'):
            s.request_dependency_bundle('demo','npm')
        (self.p/'package.json').write_text('{"changed":true}')
        fresh=s.request_dependency_bundle('demo','npm')
        self.assertFalse(s.dependency_auto_authorized(fresh))
        self.assertNotIn('retry_of',fresh)

    def test_dependency_retry_runs_worker_and_reuses_success(self):
        (self.p/'package.json').write_text('{}')
        (self.p/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old=s.request_dependency_bundle('demo','npm')
        old.update(status='ready',bundle_revision=1)
        s.write_build_record(s.dependency_folder(old['id']),old)
        failed=s.request_dependency_bundle('demo','npm')
        failed.update(status='failed',reason='ValueError')
        s.write_build_record(s.dependency_folder(failed['id']),failed)
        retry=s.request_dependency_bundle('demo','npm')
        self.assertNotEqual(failed['id'],retry['id'])
        def fake_prepare(package,lock,output,expected,*,project_name):
            self.assertEqual(project_name,'demo')
            self.assertEqual(s.sha(Path(lock)),expected)
            Path(output).write_bytes(b'fixture')
        def launch(argv,**kwargs):
            self.assertEqual(argv[-1],retry['id'])
            s.approve_dependency_request(retry['id'],automatic=True)
            return s.subprocess.CompletedProcess(argv,0)
        with patch.object(s,'prepare_npm_bundle',side_effect=fake_prepare),patch.object(s.subprocess,'run',side_effect=launch):
            s.dependency_prepare_once()
        self.assertEqual(s.get_dependency_bundle_status(retry['id'])['status'],'ready')
        self.assertEqual(s.request_dependency_bundle('demo','npm')['id'],retry['id'])
        self.assertEqual(s.get_dependency_bundle_status(failed['id']),failed)

    def test_unapproved_interrupted_dependency_retry_remains_unapproved(self):
        (self.p/'requirements.lock').write_text('demo==1 --hash=sha256:'+'a'*64+'\n')
        old=s.request_dependency_bundle('demo','pip')
        old.update(status='interrupted')
        s.write_build_record(s.dependency_folder(old['id']),old)
        retry=s.request_dependency_bundle('demo','pip')
        self.assertEqual(retry['retry_of'],old['id'])
        self.assertFalse(s.dependency_auto_authorized(retry))
        with self.assertRaises(ValueError):
            s.approve_dependency_request(retry['id'],automatic=True)

    def test_npm_registry_aliases_and_nested_overrides(self):
        item={'resolved':'https://registry.npmjs.org/foo/-/foo-1.0.0.tgz',
              'integrity':'sha512-'+'a'*86+'=='}
        lock={'lockfileVersion':3,'packages':{'':{},'node_modules/foo':item}}
        package={'dependencies':{'foo':'^1.0.0','native':'npm:@scope/pkg@^2'},
                 'overrides':{'@expo/fingerprint':{'minimatch':'11.0.9'},
                              'foo@^1':{'.':'$foo','child':'npm:other@2'}}}
        self.assertEqual(s.validate_npm_lock(package,lock),1)
        lock['packages']['node_modules/foo']['peerDependencies']={
            'native':'npm:typescript@>=7.1.0-dev.20261009.1 || >=7.1.0-beta <7.1.0-dev'}
        self.assertEqual(s.validate_npm_lock(package,lock),1)

    def test_npm_alias_and_override_unsafe_specs_rejected(self):
        lock={'lockfileVersion':3,'packages':{'':{}}}
        bad_specs=('npm:foo@https://evil.example/x','npm:foo@file:../x',
                   'npm:foo@github:a/b','npm:foo@npm:bar@1','npm:../../x',
                   'workspace:*','git+https://evil.example/x','https://evil.example/x')
        for spec in bad_specs:
            for manifest in ({'dependencies':{'x':spec}},
                             {'overrides':{'x':{'child':spec}}}):
                with self.subTest(manifest=manifest),self.assertRaises(ValueError):
                    s.validate_npm_lock(manifest,lock)
        for overrides in ({'x':'$missing'},{'x@https://evil.example/x':'1'},
                          {'.':'1'},{'x':{'.':{'a':'1'}}},[],{'x':{}}):
            with self.subTest(overrides=overrides),self.assertRaises(ValueError):
                s.validate_npm_lock({'overrides':overrides},lock)
        item={'resolved':'https://registry.npmjs.org/foo/-/foo-1.0.0.tgz',
              'integrity':'sha512-'+'a'*86+'=='}
        for bad in ({'resolved':'https://evil.example/foo.tgz'},
                    {'integrity':'sha1-abc'},{'link':True}):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                s.validate_npm_lock({'overrides':{'foo':'npm:bar@1'}},
                    {'lockfileVersion':3,'packages':{'':{},'node_modules/foo':dict(item,**bad)}})

    def test_npm_validator_revision_retries_only_old_validation_failures(self):
        (self.p/'package.json').write_text('{}')
        (self.p/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old_ids=[]
        with patch.object(s,'NPM_VALIDATOR_REVISION',1):
            for _ in range(3):
                req=s.request_dependency_bundle('demo','npm')
                old_ids.append(req['id'])
                req.update(status='failed',failure_code='VALIDATION_FAILED')
                s.write_build_record(s.dependency_folder(req['id']),req)
            with self.assertRaisesRegex(ValueError,'retry limit'):
                s.request_dependency_bundle('demo','npm')
        for _ in range(3):
            req=s.request_dependency_bundle('demo','npm')
            self.assertNotIn(req['id'],old_ids)
            self.assertEqual(req['validator_revision'],s.NPM_VALIDATOR_REVISION)
            self.assertFalse(s.dependency_auto_authorized(req))
            req.update(status='failed',failure_code='VALIDATION_FAILED')
            s.write_build_record(s.dependency_folder(req['id']),req)
        with self.assertRaisesRegex(ValueError,'retry limit'):
            s.request_dependency_bundle('demo','npm')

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
            (base/directory/'bin'/exe).chmod(0o700)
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


    def test_live_admission_capacity(self):
        with patch.object(s,'WORKERS',7),patch.object(s,'ACTIVE_WEIGHT',2),patch.object(s,'additional_resource_slots',return_value=3):
            self.assertEqual(s.admission_capacity(),5)
        with patch.object(s,'WORKERS',7),patch.object(s,'ACTIVE_WEIGHT',2),patch.object(s,'additional_resource_slots',return_value=0):
            self.assertEqual(s.admission_capacity(),2)
    def test_relative_job_cwd(self):
        (self.p/'src').mkdir()
        self.assertEqual(s.relative_job_cwd(self.p,'.'),'/work')
        self.assertEqual(s.relative_job_cwd(self.p,'src'),'/work/src')
        (self.p/'link').symlink_to(self.p/'src')
        for invalid in ('../state','/etc','link','missing','.git'):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):s.relative_job_cwd(self.p,invalid)
    def test_terminal_pty_interaction(self):
        import sys,threading,time,concurrent.futures
        jid='pty-test';log=Path(self.tmp.name)/'pty.log'
        with patch.object(s,'CANCEL',{jid:threading.Event()}),patch.object(s,'TERMINALS',{}):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                job=pool.submit(s.run_pty,jid,[sys.executable,'-u','-c','import os; print("READY",flush=True); value=input(); print("GOT:"+value,os.get_terminal_size(),flush=True)'],6,log,24,100)
                deadline=time.monotonic()+3
                while jid not in s.TERMINALS and time.monotonic()<deadline:time.sleep(.02)
                self.assertIn(jid,s.TERMINALS)
                s.terminal_resize(jid,30,90)
                self.assertEqual(s.terminal_write(jid,'hello\n')['remaining'],0)
                self.assertEqual(job.result(timeout=8),(0,None))
            output=log.read_text()
            self.assertIn('GOT:hello',output)
            self.assertIn('columns=90, lines=30',output)
            self.assertNotIn(jid,s.TERMINALS)
            with self.assertRaises(ValueError):s.terminal_write(jid,'again')
    def test_terminal_validation(self):
        with self.assertRaises(ValueError):s.run_terminal('demo',['echo'],rows=1)
        with self.assertRaises(ValueError):s.terminal_write('missing','x'*4097)
        with self.assertRaises(ValueError):s.terminal_resize('missing',24,100)
    def test_terminal_cancel(self):
        import sys,threading,time,concurrent.futures
        jid='cancel-pty';log=Path(self.tmp.name)/'cancel.log'
        flag=threading.Event()
        with patch.object(s,'CANCEL',{jid:flag}),patch.object(s,'TERMINALS',{}):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(s.run_pty,jid,[sys.executable,'-u','-c','import time; print("READY",flush=True); time.sleep(30)'],10,log,24,100)
                deadline=time.monotonic()+3
                while jid not in s.TERMINALS and time.monotonic()<deadline:time.sleep(.02)
                self.assertIn(jid,s.TERMINALS)
                flag.set()
                rc,reason=future.result(timeout=5)
                self.assertEqual(reason,'cancelled')
                self.assertNotEqual(rc,0)


    def test_batch_preflight_and_capacity(self):
        valid={'project':'demo','argv':['echo','one']}
        invalid={'project':'demo','argv':[]}
        with patch.object(s,'JOBS',{}),patch.object(s.shutil,'which',return_value='/usr/bin/bwrap'),patch.object(s,'_enqueue',return_value={'id':'one'}) as enqueue:
            with self.assertRaises(ValueError): s.run_batch([valid,invalid])
            enqueue.assert_not_called()
            with patch.object(s,'WORKERS',1):
                with self.assertRaises(ValueError):s.run_batch([valid]*5)
            enqueue.assert_not_called()
            result=s.run_batch([valid,{'project':'demo','argv':['echo','two'],'cwd':'src'}])
            self.assertEqual(result['submitted'],2)
            self.assertEqual(enqueue.call_args.kwargs['cwd'],'src')
    def test_wait_jobs_terminal_and_pending(self):
        with patch.object(s,'JOBS',{'a':{'id':'a','status':'succeeded'},'b':{'id':'b','status':'running'}}):
            result=s.wait_jobs(['a','b'],0)
            self.assertFalse(result['all_terminal'])
            self.assertEqual(result['pending'],['b'])
            self.assertTrue(s.wait_jobs(['a'],0)['all_terminal'])
            with self.assertRaises(ValueError):s.wait_jobs(['a','a'],0)


    def test_docker_request_and_status(self):
        (self.p/'Dockerfile').write_text('FROM scratch\n')
        h=s.digest(b'FROM scratch\n')
        with self.assertRaises(ValueError):s.request_docker_build('demo','Dockerfile','0'*64)
        req=s.request_docker_build('demo','Dockerfile',h)
        self.assertEqual(req['status'],'awaiting_approval')
        self.assertEqual(s.get_docker_build_status(req['id'])['request']['dockerfile_sha256'],h)
        self.assertEqual(s.get_docker_build_status(req['id'])['output'],'')
        with self.assertRaises(ValueError):s.get_docker_build_status('../escape')
        (self.p/'src').mkdir()
        with self.assertRaises(ValueError):s.request_docker_build('demo','Dockerfile',h,'src')
    def test_docker_context_fingerprint(self):
        (self.p/'a').write_text('one')
        first,count=s.fingerprint_context(self.p)
        self.assertEqual(count,1)
        (self.p/'a').write_text('two')
        self.assertNotEqual(s.fingerprint_context(self.p)[0],first)
        (self.p/'link').symlink_to(self.p/'a')
        with self.assertRaises(ValueError):s.fingerprint_context(self.p)
    def test_docker_local_approval_and_execution(self):
        import socket as sock
        import subprocess
        (self.p/'Dockerfile').write_text('FROM scratch\n')
        (self.p/'.env').write_text('not copied')
        h=s.digest(b'FROM scratch\n')
        # A fake local socket and Docker process: no real daemon interaction in the test.
        with sock.socket(sock.AF_UNIX) as listener:
            socket_path=Path(self.tmp.name)/'docker.sock'
            listener.bind(str(socket_path))
            original=s.Path
            def path_factory(*args):
                if args==('/var/run/docker.sock',):return socket_path
                return original(*args)
            req=s.request_docker_build('demo','Dockerfile',h)
            with patch.object(s,'Path',side_effect=path_factory),patch.object(s.shutil,'which',return_value='/usr/bin/docker'),patch.object(s,'check_docker_buildx',return_value='buildx test'),patch.object(s,'check_docker_daemon',return_value='29.1.3'),patch.object(s.subprocess,'Popen') as popen:
                def deny(summary):
                    self.assertFalse((original(summary['staged_context'])/'.env').exists())
                    return False
                self.assertEqual(s.execute_local_docker_build(req['id'],deny)['status'],'cancelled')
                popen.assert_not_called()
            req=s.request_docker_build('demo','Dockerfile',h)
            with patch.object(s,'Path',side_effect=path_factory),patch.object(s.shutil,'which',return_value='/usr/bin/docker'),patch.object(s,'check_docker_buildx',return_value='buildx test'),patch.object(s,'check_docker_daemon',return_value='29.1.3'),patch.object(s.subprocess,'Popen') as popen:
                popen.return_value.poll.return_value=0
                popen.return_value.wait.return_value=0
                result=s.execute_local_docker_build(req['id'],lambda summary:True)
                self.assertEqual(result['status'],'succeeded')
                argv=popen.call_args.args[0]
                self.assertEqual(argv[argv.index('--network')+1],'none')
                self.assertIn('--pull=false',argv)
                self.assertNotIn('--privileged',argv)
                self.assertNotIn('DOCKER_HOST',popen.call_args.kwargs['env'])


    def test_buildx_preflight_uses_isolated_config(self):
        from subprocess import CompletedProcess
        env={'HOME':'/tmp/test','DOCKER_BUILDKIT':'1'}
        with patch.object(s.subprocess,'run',return_value=CompletedProcess([],0,b'buildx v0.20')) as run:
            self.assertEqual(s.check_docker_buildx('/usr/bin/docker','/var/run/docker.sock','/tmp/isolated',env),'buildx v0.20')
            self.assertEqual(run.call_args.args[0],['/usr/bin/docker','--host','unix:///var/run/docker.sock','--config','/tmp/isolated','buildx','version'])
            self.assertEqual(run.call_args.kwargs['env'],env)
        with patch.object(s.subprocess,'run',return_value=CompletedProcess([],1,b'unknown command')):
            with self.assertRaisesRegex(s.DockerPreflightError,'docker-buildx'):
                s.check_docker_buildx('/usr/bin/docker','/var/run/docker.sock','/tmp/isolated',env)


    def test_daemon_preflight_rejects_unreachable_socket(self):
        from subprocess import CompletedProcess
        env={'HOME':'/tmp/test','DOCKER_BUILDKIT':'1'}
        with patch.object(s.subprocess,'run',return_value=CompletedProcess([],0,b'29.1.3\n')) as run:
            self.assertEqual(s.check_docker_daemon('/usr/bin/docker','/var/run/docker.sock','/tmp/isolated',env),'29.1.3')
            self.assertEqual(run.call_args.args[0],['/usr/bin/docker','--host','unix:///var/run/docker.sock','--config','/tmp/isolated','version','--format','{{.Server.Version}}'])
            self.assertEqual(run.call_args.kwargs['env'],env)
        for rc,output in [(1,b'permission denied'),(0,b'')]:
            with self.subTest(rc=rc,output=output),patch.object(s.subprocess,'run',return_value=CompletedProcess([],rc,output)):
                with self.assertRaises(s.DockerPreflightError):
                    s.check_docker_daemon('/usr/bin/docker','/var/run/docker.sock','/tmp/isolated',env)

    def test_failed_docker_process_with_no_output_is_recorded(self):
        import socket as sock
        (self.p/'Dockerfile').write_text('FROM scratch\n')
        h=s.digest(b'FROM scratch\n')
        with sock.socket(sock.AF_UNIX) as listener:
            socket_path=Path(self.tmp.name)/'docker.sock'
            listener.bind(str(socket_path))
            original=s.Path
            def path_factory(*args):
                if args==('/var/run/docker.sock',):return socket_path
                return original(*args)
            req=s.request_docker_build('demo','Dockerfile',h)
            with patch.object(s,'Path',side_effect=path_factory),patch.object(s.shutil,'which',return_value='/usr/bin/docker'),patch.object(s,'check_docker_buildx',return_value='buildx test'),patch.object(s,'check_docker_daemon',return_value='29.1.3'),patch.object(s.subprocess,'Popen') as popen:
                popen.return_value.poll.return_value=1
                popen.return_value.wait.return_value=1
                result=s.execute_local_docker_build(req['id'],lambda summary:True)
            self.assertEqual(result['status'],'failed')
            self.assertEqual(result['exit_code'],1)
            self.assertEqual(result['log_bytes'],0)
            self.assertIn('Docker exited without emitting output; exit_code=1',s.get_docker_build_status(req['id'])['output'])


class HostOperationTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name);self.workspace=root/'workspace';self.workspace.mkdir()
        (self.workspace/'demo').mkdir();(self.workspace/'other').mkdir()
        self.state=root/'state';self.trusted=root/'trusted';self.trusted.mkdir(mode=0o700)
        self.executable=self.trusted/'approved'
        self.executable.write_text('#!/bin/sh\nprintf "SYNTHETIC_RESULT\\n"\n');self.executable.chmod(0o700)
        for name,value in [('ROOT',self.workspace),('STATE',self.state),('PROJECTS',('demo','other'))]:
            patcher=patch.object(s,name,value);patcher.start();self.addCleanup(patcher.stop)
        self.entry={'project':'demo','argv':[str(self.executable)],'cwd':str(self.trusted),
                    'pins':{str(self.executable):hashlib.sha256(self.executable.read_bytes()).hexdigest()},
                    'timeout':5,'approval':'once','output':'reviewed-text'}

    def install(self,**changes):
        self.entry.update(changes)
        s.host_ops_save(s.host_ops_root()/'policy.json',{'version':1,'operations':{'diagnostic':self.entry}})

    def execute(self,job):
        directory,record=s.host_ops_record(job['id'])
        self.assertEqual(record['status'],'queued')
        record['status']='running';s.host_ops_save(directory/'status.json',record)
        s.host_ops_run(directory,record)
        return s.host_operation_status('demo',job['id'])

    def test_disabled_and_no_remote_approval_or_arbitrary_argv(self):
        self.assertEqual([],s.host_operation_list('demo')['operations'])
        with self.assertRaises(ValueError):s.host_operation_submit('demo','diagnostic')
        registry=s.capability_registry()
        self.assertNotIn('host.operation.approve',registry)
        self.assertNotIn('host.operation.install_policy',registry)
        self.install()
        with self.assertRaises(ValueError):
            s.invoke_capability('host.operation.submit',{'project':'demo','operation':'diagnostic','argv':['echo','unexpected']})
        with self.assertRaises(ValueError):s.host_operation_submit('other','diagnostic')

    def test_real_local_subprocess_and_durable_result(self):
        self.install()
        job=s.host_operation_submit('demo','diagnostic')
        with self.assertRaises(RuntimeError):s.host_operation_submit('demo','diagnostic')
        with self.assertRaises(ValueError):s.host_operation_status('other',job['id'])
        self.assertEqual('succeeded',self.execute(job)['status'])
        self.assertEqual('SYNTHETIC_RESULT\n',s.host_operation_logs('demo',job['id'])['text'])
        self.assertEqual(0,s.host_operation_status('demo',job['id'])['exit_code'])

    def test_host_request_key_reconnects_without_replaying_even_after_revocation(self):
        self.install()
        ready=s.host_operation_readiness('demo',['diagnostic'])
        self.assertTrue(ready['ready'])
        fingerprint=ready['operations'][0]['fingerprint']
        job=s.host_operation_submit('demo','diagnostic','task:step:1',fingerprint)
        self.assertEqual(job,s.host_operation_submit('demo','diagnostic','task:step:1',fingerprint))
        done=self.execute(job)
        self.assertEqual('succeeded',done['status'])
        self.assertEqual(done,s.host_operation_submit('demo','diagnostic','task:step:1',fingerprint))
        s.host_ops_save(s.host_ops_root()/'policy.json',{'version':1,'operations':{}})
        self.assertEqual(done,s.host_operation_submit('demo','diagnostic','task:step:1',fingerprint))
        with self.assertRaises(ValueError):
            s.host_operation_submit('demo','diagnostic','new-attempt',fingerprint)
        self.assertEqual([job['id']],[x['id'] for x in s.host_operation_history('demo')['jobs']])
        self.assertEqual([],s.host_operation_history('other')['jobs'])

    def test_host_checklist_readiness_and_pinned_request_reject_changes(self):
        self.install()
        ready=s.invoke_capability('host.operation.readiness',{'project':'demo','operations':['diagnostic','missing']})
        self.assertFalse(ready['ready'])
        self.assertEqual(['ready','not_enabled'],[x['status'] for x in ready['operations']])
        self.assertEqual([],s.host_operation_history('demo')['jobs'])
        fingerprint=ready['operations'][0]['fingerprint']
        self.install(output='status')
        with self.assertRaises(ValueError):
            s.host_operation_submit('demo','diagnostic','attempt',fingerprint)
        self.assertEqual([],s.host_operation_history('demo')['jobs'])
        self.install(approval='each')
        ready=s.host_operation_readiness('demo',['diagnostic'])
        self.assertEqual('local_approval_required',ready['operations'][0]['status'])
        job=s.host_operation_submit('demo','diagnostic','attempt')
        self.assertEqual('awaiting_local_approval',job['status'])
        self.assertEqual(job,s.host_operation_submit('demo','diagnostic','attempt'))
        with self.assertRaises(ValueError):s.host_operation_submit('demo','different','attempt')
        with self.assertRaises(ValueError):s.host_operation_submit('demo','diagnostic','attempt','0'*64)
        self.assertEqual('not_enabled',s.host_operation_readiness('other',['diagnostic'])['operations'][0]['status'])

    def test_host_failed_receipt_requires_explicit_new_key_for_retry(self):
        self.install()
        job=s.host_operation_submit('demo','diagnostic','attempt:1')
        directory,record=s.host_ops_record(job['id'])
        record.update(status='failed',exit_code=1,diagnostic_code='HOST_PROCESS_EXIT_NONZERO')
        s.host_ops_save(directory/'status.json',record)
        self.assertEqual('failed',s.host_operation_submit('demo','diagnostic','attempt:1')['status'])
        retry=s.host_operation_submit('demo','diagnostic','attempt:2')
        self.assertNotEqual(job['id'],retry['id'])
        self.assertEqual('queued',retry['status'])
        self.assertTrue(s.host_operation_history('demo','diagnostic',1)['truncated'])
        self.assertEqual(retry['id'],s.host_operation_history('demo','diagnostic',1)['jobs'][0]['id'])

    def test_failed_recipe_exposes_only_fixed_diagnostic(self):
        import hashlib, json
        for payload,expected,mode in [
                ('{"status":"RELEASE_DOCKER_BUILD_FAILED","production_changed":false}','RELEASE_DOCKER_BUILD_FAILED','reviewed-text'),
                ('{"status":"RELEASE_OPERATION_FAILED","production_changed":false,"secret":"SYNTHETIC_SECRET"}','HOST_PROCESS_EXIT_NONZERO','reviewed-text'),
                ('SYNTHETIC_SECRET','HOST_PROCESS_EXIT_NONZERO','reviewed-text'),
                ('{"status":"RELEASE_DOCKER_BUILD_FAILED","production_changed":false}','HOST_PROCESS_EXIT_NONZERO','status')]:
            self.executable.write_text("#!/bin/sh\nprintf '%s\\n' '"+payload+"'\nprintf 'SYNTHETIC_STDERR' >&2\nexit 7\n")
            self.install(output=mode,pins={str(self.executable):hashlib.sha256(self.executable.read_bytes()).hexdigest()})
            job=s.host_operation_submit('demo','diagnostic')
            result=self.execute(job)
            self.assertEqual('failed',result['status'])
            self.assertEqual(7,result['exit_code'])
            self.assertEqual(expected,result['diagnostic_code'])
            log=s.host_operation_logs('demo',job['id'])['text']
            self.assertNotIn('SYNTHETIC_SECRET',log)
            self.assertNotIn('SYNTHETIC_STDERR',log)
            if mode=='reviewed-text':
                self.assertEqual({'diagnostic_code':expected},json.loads(log))
            else:self.assertEqual('',log)

    def test_local_approval_and_status_only(self):
        self.install(approval='each',output='status')
        job=s.host_operation_submit('demo','diagnostic')
        self.assertEqual('awaiting_local_approval',job['status'])
        s.host_ops_approve_local(job['id'])
        self.assertEqual('succeeded',self.execute(job)['status'])
        self.assertEqual('',s.host_operation_logs('demo',job['id'])['text'])

    def test_pin_change_and_project_executable_rejected(self):
        self.install()
        job=s.host_operation_submit('demo','diagnostic')
        self.executable.write_text('#!/bin/sh\nexit 9\n')
        self.assertEqual('failed',self.execute(job)['status'])
        with self.assertRaises(ValueError):s.host_operation_submit('demo','diagnostic')
        self.install(cwd=str(self.workspace/'demo'))
        with self.assertRaises(ValueError):s.host_operation_submit('demo','diagnostic')

    def test_cancel_pending_and_policy_change(self):
        self.install()
        job=s.host_operation_submit('demo','diagnostic')
        self.assertEqual('cancelled',s.host_operation_cancel('demo',job['id'])['status'])
        next_job=s.host_operation_submit('demo','diagnostic')
        self.install(output='status')
        self.assertEqual('policy_changed',self.execute(next_job)['status'])

    def test_timeout_and_output_limit(self):
        import hashlib
        for command,expected in [('sleep 20','timeout'),('head -c 70000 /dev/zero','output_limit')]:
            self.executable.write_text('#!/bin/sh\n'+command+'\n')
            self.install(timeout=1,pins={str(self.executable):hashlib.sha256(self.executable.read_bytes()).hexdigest()})
            job=s.host_operation_submit('demo','diagnostic')
            result=self.execute(job)
            self.assertEqual(expected,result['status'])
            self.assertEqual('',s.host_operation_logs('demo',job['id'])['text'])

    def test_fixed_diagnostics_only_return_safe_metadata(self):
        from subprocess import CompletedProcess
        with patch.object(s.shutil,'which',return_value='/usr/bin/docker'),patch.object(s.subprocess,'run',return_value=CompletedProcess([],0,'29.1.3\n','')) as run:
            self.assertEqual({'docker':'READY','version':'29.1.3'},s.host_ops_diagnostic('docker-status'))
            self.assertEqual(['--host=unix:///var/run/docker.sock','info','--format','{{.ServerVersion}}'],run.call_args.args[0][1:])
        for name,value in [('windows-bitlocker',b'{"protection":"On","status":"FullyEncrypted","percentage":100}'),('windows-maintenance',b'{"state":"Ready"}')]:
            with patch.object(s.subprocess,'run',return_value=CompletedProcess([],0,value,b'')):
                self.assertIsInstance(s.host_ops_diagnostic(name),dict)
        with patch.object(s.subprocess,'run',return_value=CompletedProcess([],0,b'{"state":"secret"}',b'')):
            with self.assertRaises(ValueError):s.host_ops_diagnostic('windows-maintenance')
        with self.assertRaises(ValueError):s.host_ops_diagnostic('arbitrary')


    def test_fifa_lan_fixed_commands_and_public_result(self):
        status=s.fifa_lan_service_command(False)
        repair=s.fifa_lan_service_command(True)
        self.assertIn("if($false -and",status)
        self.assertIn("if($true -and",repair)
        self.assertIn("Start-Service -Name $n",repair)
        for forbidden in ("Restart-Service","Stop-Service","Set-Service","Disable-NetAdapter","Set-NetFirewallProfile","RunAs","netsh"):
            self.assertNotIn(forbidden,repair)
        valid={"apple_mobile_device":{"state":"Running","action":"none"},"bonjour":{"state":"Stopped","action":"none"}}
        self.assertEqual(s.fifa_lan_validate_service_result(valid,False),valid)
        changed={**valid,"bonjour":{"state":"Running","action":"started"}}
        self.assertEqual(s.fifa_lan_validate_service_result(changed,True),changed)
        with self.assertRaises(ValueError):s.fifa_lan_validate_service_result(changed,False)
        with self.assertRaises(ValueError):s.fifa_lan_validate_service_result({**valid,"raw":"private"},True)
        self.assertNotIn("host.operation.enable_fifa_lan",s.capability_registry())
        with self.assertRaises(ValueError):s.host_ops_fifa_lan("arbitrary","172.30.1.30","/tmp/not-python")

    def test_fifa_recipe_review_preserves_other_operations(self):
        import sys
        names=['fifa16.lan-status','fifa16.lan-start-services']
        old={name:{**self.entry,'project':'fifa16'} for name in names}
        new={name:{**entry,'timeout':125} for name,entry in old.items()}
        policy={**old,'diagnostic':self.entry}
        s.host_ops_save(s.host_ops_root()/'policy.json',{'version':1,'operations':policy})
        with patch.object(s,'host_ops_fifa_lan_entries',return_value=new),patch.object(sys.stdin,'isatty',return_value=True),patch.object(sys.stdout,'isatty',return_value=True),patch('builtins.print'),patch('builtins.input',return_value='REVIEW FIFA LAN'):
            self.assertEqual(s.host_ops_review_fifa_lan('host','python')['status'],'reviewed')
        self.assertEqual(s.host_ops_policy(),{**new,'diagnostic':self.entry})
        self.assertNotIn('host.operation.review_fifa_lan',s.capability_registry())

    def test_fifa_recipe_review_rejects_noninteractive_decline_and_changed_tools(self):
        import sys
        names=['fifa16.lan-status','fifa16.lan-start-services']
        old={name:{**self.entry,'project':'fifa16'} for name in names}
        new={name:{**entry,'timeout':125} for name,entry in old.items()}
        policy={**old,'diagnostic':self.entry}
        s.host_ops_save(s.host_ops_root()/'policy.json',{'version':1,'operations':policy})
        with patch.object(sys.stdin,'isatty',return_value=False):
            with self.assertRaises(ValueError):s.host_ops_review_fifa_lan('host','python')
        with patch.object(sys.stdin,'isatty',return_value=True),patch.object(sys.stdout,'isatty',return_value=True),patch('builtins.print'):
            with patch.object(s,'host_ops_fifa_lan_entries',return_value=new),patch('builtins.input',return_value='no'):
                self.assertEqual(s.host_ops_review_fifa_lan('host','python')['status'],'declined')
            with patch.object(s,'host_ops_fifa_lan_entries',side_effect=[new,old]),patch('builtins.input',return_value='REVIEW FIFA LAN'):
                with self.assertRaises(ValueError):s.host_ops_review_fifa_lan('host','python')
        self.assertEqual(s.host_ops_policy(),policy)

    def test_fifa_user_bus_missing_unsafe_and_owned_socket(self):
        from types import SimpleNamespace
        import stat
        with patch.object(s.Path,'lstat',side_effect=FileNotFoundError):
            self.assertEqual(s.fifa_local_user_bus_env(),({},'socket_missing'))
        uid=s.os.getuid()
        directory=SimpleNamespace(st_mode=stat.S_IFDIR|0o700,st_uid=uid)
        wrong=SimpleNamespace(st_mode=stat.S_IFSOCK|0o600,st_uid=uid+1)
        with patch.object(s.Path,'lstat',side_effect=[directory,wrong]):
            self.assertEqual(s.fifa_local_user_bus_env(),({},'unsafe_session_bus'))
        socket=SimpleNamespace(st_mode=stat.S_IFSOCK|0o600,st_uid=uid)
        with patch.object(s.Path,'lstat',side_effect=[directory,socket]):
            env,status=s.fifa_local_user_bus_env()
            self.assertEqual(status,'socket_present')
            self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'],f'unix:path=/run/user/{uid}/bus')

    def test_symlink_policy_rejected(self):
        self.install()
        policy=s.host_ops_root()/'policy.json'
        original=self.trusted/'policy-copy.json';policy.rename(original);policy.symlink_to(original)
        with self.assertRaises(OSError):s.host_operation_list('demo')


class AttachmentUploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.workspace=root/'workspace';self.workspace.mkdir()
        for name in ('demo','other'):(self.workspace/name).mkdir()
        self.state=root/'state'
        self.patches=[patch.object(s,'ROOT',self.workspace),patch.object(s,'STATE',self.state),patch.object(s,'PROJECTS',('demo','other')),patch.object(s,'DYNAMIC_PROJECTS',{})]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def begin(self,data=b'\x00\xff\x89PNG\r\n',name='photo.png',sha=None):
        import hashlib
        return s.invoke_capability('file.upload.begin',{'project':'demo','filename':name,'size':len(data),'sha256':sha or hashlib.sha256(data).hexdigest()})['upload_id']
    def chunk(self,uid,data,offset=0,project='demo'):
        import base64
        return s.invoke_capability('file.upload.chunk',{'project':project,'upload_id':uid,'offset':offset,'data_base64':base64.b64encode(data).decode('ascii')})
    def test_binary_roundtrip_resume_and_private_destination(self):
        data=b'\x00\xff\x89PNG\r\n';uid=self.begin(data)
        self.assertEqual(self.chunk(uid,data[:4])['received'],4)
        self.assertEqual(self.chunk(uid,data[:4])['received'],4)
        self.assertEqual(s.upload_status('demo',uid)['received'],4)
        self.chunk(uid,data[4:],4)
        r=s.invoke_capability('file.upload.complete',{'project':'demo','upload_id':uid})
        self.assertEqual(r['status'],'complete')
        path=Path(r['path'])
        self.assertEqual(path.read_bytes(),data)
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertTrue(path.is_relative_to(self.state/'attachments'/'demo'))
        self.assertFalse(path.is_relative_to(self.workspace))
        self.assertEqual(s.upload_complete('demo',uid),r)
        with self.assertRaises(ValueError):s.upload_abort('demo',uid)
        self.assertNotIn('data_base64',(self.state/'audit.jsonl').read_text())
    def test_wrong_offset_retry_and_cross_project(self):
        uid=self.begin(b'abcdef')
        with self.assertRaises(ValueError):self.chunk(uid,b'abc',1)
        self.chunk(uid,b'abc')
        with self.assertRaises(ValueError):self.chunk(uid,b'xxx')
        with self.assertRaises(ValueError):self.chunk(uid,b'def',3,project='other')
        with self.assertRaises(ValueError):s.upload_complete('demo',uid)
        with self.assertRaises(ValueError):s.upload_chunk('demo',uid,3,'!!!!')
        self.assertEqual(s.upload_status('demo',uid)['received'],3)
        self.assertEqual(s.upload_abort('demo',uid)['status'],'aborted')
        with self.assertRaises(ValueError):s.upload_status('demo',uid)
    def test_invalid_paths_sizes_hash_and_quota(self):
        for name in ('../photo.png','/tmp/p.png','photo.exe','.env','secret.png','a..png'):
            with self.assertRaises(ValueError):self.begin(name=name)
        with self.assertRaises(ValueError):s.upload_begin('demo','photo.png',s.UPLOAD_MAX+1,'a'*64)
        with self.assertRaises(ValueError):s.upload_begin('demo','photo.png',0,'a'*64)
        uid=self.begin(b'abc',sha='0'*64);self.chunk(uid,b'abc')
        with self.assertRaises(ValueError):s.upload_complete('demo',uid)
        self.assertEqual(s.upload_status('demo',uid)['status'],'receiving')
        with patch.object(s,'UPLOAD_QUOTA',4):
            with self.assertRaises(ValueError):self.begin(b'xx')
    def test_symlink_and_hardlink_rejected(self):
        uid=self.begin(b'abc');d=self.state/'attachments'/'demo'/uid
        outside=Path(self.tmp.name)/'outside';outside.write_bytes(b'abc');outside.chmod(0o600)
        part=d/'payload.part';part.unlink();part.symlink_to(outside)
        with self.assertRaises(ValueError):self.chunk(uid,b'abc')
        part.unlink();os.link(outside,part)
        with self.assertRaises(ValueError):s.upload_status('demo',uid)
        self.assertEqual(outside.read_bytes(),b'abc')
    def test_multiple_chunks_and_maximum_chunk_size(self):
        data=bytes(range(256))*2048
        uid=self.begin(data)
        with self.assertRaises(ValueError):self.chunk(uid,data[:s.UPLOAD_CHUNK+1])
        for offset in range(0,len(data),s.UPLOAD_CHUNK):
            part=data[offset:offset+s.UPLOAD_CHUNK]
            self.assertEqual(self.chunk(uid,part,offset)['received'],offset+len(part))
        self.assertEqual(Path(s.upload_complete('demo',uid)['path']).read_bytes(),data)
    def test_session_limit_and_expiry(self):
        uid=self.begin(b'abc')
        with patch.object(s,'UPLOAD_SESSIONS',1):
            with self.assertRaises(ValueError):self.begin(b'def')
            d=self.state/'attachments'/'demo'/uid
            r=s.upload_record(d);r['created']-=s.UPLOAD_TTL+1;s.upload_save(d,r)
            new=self.begin(b'def')
            self.assertNotEqual(new,uid)
            self.assertFalse(d.exists())

if __name__=='__main__':unittest.main()
