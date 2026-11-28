import contextlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import server as s

ops=runpy.run_path(str(Path(__file__).with_name('local-preflight.py')))


class UniversalTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'workspace';self.root.mkdir()
        self.state=Path(self.tmp.name)/'state'
        self.patchers=[patch.object(s,'ROOT',self.root),patch.object(s,'STATE',self.state),
                       patch.object(s,'PROJECTS',()),patch.object(s,'PROJECT_CONFIG',{}),
                       patch.object(s,'DYNAMIC_PROJECTS',{}),patch.object(s,'JOBS',{})]
        for p in self.patchers:p.start();self.addCleanup(p.stop)

    def test_new_project_and_recovery_refuse_existing(self):
        (self.root/'Existing').mkdir()
        for name in ('Existing','../escape','.hidden','my-secrets'):
            with self.subTest(name=name),self.assertRaises(ValueError):s.create_project(name)
        result=s.create_project('Demo','test project')
        p=self.root/'Demo'
        self.assertEqual(s.list_projects(),['Demo'])
        self.assertEqual(s.git_inspect('Demo','head')['output'].strip(),result['head'])
        self.assertTrue((p/'AGENTS.md').is_file())
        self.assertEqual(s.git_inspect('Demo','status')['output'].strip(),'## main')
        with self.assertRaises(ValueError):s.create_project('Demo')
        s.DYNAMIC_PROJECTS.clear()
        self.assertEqual(s.recover_projects(),1)
        self.assertEqual(s.project_root('Demo'),p)
        p.rename(self.root/'old')
        p.mkdir()
        with self.assertRaises(ValueError):s.project_root('Demo')

    def test_generic_stack_detection_and_action(self):
        s.create_project('Polyglot')
        p=self.root/'Polyglot'
        (p/'package.json').write_text(json.dumps({'scripts':{'test':'node test.js','build':'vite build'},'dependencies':{'react':'1'},'engines':{'node':'>=20'}}))
        (p/'package-lock.json').write_text('{}')
        (p/'pyproject.toml').write_text('[tool.pytest.ini_options]\n')
        (p/'Cargo.toml').write_text('[package]\n')
        (p/'go.mod').write_text('module demo\n')
        profile=s.project_profile('Polyglot')
        self.assertEqual({x['stack'] for x in profile['stacks']},{'javascript','python','rust','go'})
        js=next(x for x in profile['stacks'] if x['stack']=='javascript')
        self.assertEqual(js['details']['frameworks'],['react'])
        self.assertEqual(js['actions']['test'],[['npm','run','test']])
        with patch.object(s.shutil,'which',return_value='/usr/bin/node'),patch.object(s,'run_pipeline',return_value={'id':'job'}) as run:
            self.assertEqual(s.run_project_action('Polyglot','javascript','test'),{'id':'job'})
            run.assert_called_once_with('Polyglot',[['npm','run','test']],300,cwd='.')
        with self.assertRaises(ValueError):s.run_project_action('Polyglot','javascript','deploy')

    def test_task_persistence_and_real_evidence(self):
        s.create_project('Demo')
        t=s.create_task('Demo','Add feature',['implement','test'])
        self.assertEqual(s.get_task(t['id'])['steps'][0]['status'],'pending')
        with self.assertRaises(ValueError):s.update_task(t['id'],0,1,'passed',[])
        jid='a'*32
        s.JOBS[jid]={'id':jid,'project':'Demo','status':'succeeded'}
        got=s.update_task(t['id'],0,1,'passed',[jid],'tested')
        self.assertEqual(got['revision'],1)
        self.assertEqual(s.get_task(t['id'])['steps'][1]['job_ids'],[jid])
        with self.assertRaises(ValueError):s.update_task(t['id'],0,1,'passed',[jid])

    def test_web_check_executes_real_loopback_http(self):
        s.create_project('WebDemo')
        p=self.root/'WebDemo';(p/'index.html').write_text('<h1>DEMO_OK</h1>')
        with patch.object(s.shutil,'which',return_value='/usr/bin/bwrap'),patch.object(s,'_enqueue',side_effect=lambda project,argv,*a,**kw:argv):
            argv=s.run_web_check('WebDemo',['python3','-m','http.server','18881','--bind','127.0.0.1'],18881,expected_text='DEMO_OK',timeout_seconds=30)
        result=subprocess.run(argv,cwd=p,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=35)
        self.assertEqual(result.returncode,0,result.stdout)
        self.assertIn('WEB CHECK PASS',result.stdout)
        with self.assertRaises(ValueError):s.run_web_check('WebDemo',['python3'],18881,path='//external.example')

    def test_offline_bundle_requires_local_approved_hash(self):
        s.create_project('Demo')
        with self.assertRaises(ValueError):s.run_with_dependencies('Demo','npm','cache.zip',[['npm','test']])
        s.PROJECT_CONFIG['Demo']={'inputs':{'cache.zip':'/synthetic/cache.zip'},'input_hashes':{'cache.zip':'a'*64}}
        with patch.object(s.shutil,'which',return_value='/usr/bin/bwrap'),patch.object(s,'_enqueue',side_effect=lambda project,argv,*a,**kw:argv):
            argv=s.run_with_dependencies('Demo','npm','cache.zip',[['npm','test']])
        compile(argv[2],'<dependency runner>','exec')
        self.assertIn('--offline',argv[2]);self.assertIn('--ignore-scripts',argv[2])

    def test_npm_registry_lock_rejects_git_file_and_unpinned(self):
        package={'name':'demo'}
        item={'resolved':'https://registry.npmjs.org/foo/-/foo-1.0.0.tgz','integrity':'sha512-'+'a'*86+'=='}
        lock={'lockfileVersion':3,'packages':{'':{},'node_modules/foo':item}}
        self.assertEqual(ops['validate_npm_lock'](package,lock),1)
        for bad in [{'resolved':'https://example.com/foo.tgz'},{'resolved':'git+ssh://github.com/foo/bar'},{'integrity':'sha1-abc'},{'link':True}]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                ops['validate_npm_lock'](package,{'lockfileVersion':3,'packages':{'':{},'node_modules/foo':{**item,**bad}}})

    def test_explicit_local_existing_registration(self):
        p=self.root/'Existing';p.mkdir()
        conf=Path(self.tmp.name)/'config.json'
        conf.write_text(json.dumps({'workspace':str(self.root),'projects':{},'worker_limit':7}))
        self.assertEqual(ops['register_existing'](conf,'Existing'),p)
        self.assertIn('Existing',json.loads(conf.read_text())['projects'])
        (self.root/'Link').symlink_to(p)
        with self.assertRaises(ValueError):ops['register_existing'](conf,'Link')



    def test_dependency_request_dedup_approval_and_no_restart(self):
        s.create_project('Deps')
        root=self.root/'Deps';lock=root/'requirements.lock'
        lock.write_text('demo==1 --hash=sha256:'+'a'*64+'\n')
        req=s.request_dependency_bundle('Deps','pip')
        self.assertEqual(req['status'],'awaiting_approval')
        self.assertEqual(s.request_dependency_bundle('Deps','pip')['id'],req['id'])
        self.assertEqual(s.get_dependency_bundle_status(req['id']),req)
        label='dependency-'+req['id']+'.zip'
        with self.assertRaises(ValueError):s.run_with_dependencies('Deps','pip',label,[['python3','-V']])
        lock.write_text('changed')
        with self.assertRaisesRegex(ValueError,'changed'):
            ops['approve_dependency_request'](req['id'])
        lock.write_text('demo==1 --hash=sha256:'+'a'*64+'\n')
        def fake_fetch(source,output):
            import zipfile
            with zipfile.ZipFile(output,'w') as z:z.write(source,'requirements.lock')
        with patch.dict(ops['approve_dependency_request'].__globals__,{'prepare_wheelhouse':fake_fetch}):
            ready=ops['approve_dependency_request'](req['id'])
        self.assertEqual(ready['status'],'ready')
        self.assertEqual(ready['bundle_label'],label)
        self.assertEqual(s.get_dependency_bundle_status(req['id'])['bundle_sha256'],ready['bundle_sha256'])
        with patch.object(s.shutil,'which',return_value='/usr/bin/bwrap'),patch.object(s,'_enqueue',return_value={'id':'job'}) as enq:
            self.assertEqual(s.run_with_dependencies('Deps','pip',label,[['python3','-V']]),{'id':'job'})
            compile(enq.call_args.args[1][2],'<pip dependency runner>','exec')
            self.assertEqual(enq.call_args.kwargs['dependency_request'],req['id'])
        s.create_project('Other')
        with self.assertRaises(ValueError):s.approved_dependency_bundle(req['id'],'Other')
        with self.assertRaises(ValueError):s.approved_dependency_bundle(req['id'],'Deps','npm')

    def test_npm_manifest_protocols_rejected(self):
        lock={'lockfileVersion':3,'packages':{'':{}}}
        for spec in ('git+https://github.com/a/b','file:../other','https://example.com/a.tgz','github:a/b','workspace:*'):
            with self.subTest(spec=spec),self.assertRaises(ValueError):
                ops['validate_npm_lock']({'dependencies':{'x':spec}},lock)


    def test_publish_new_github_requires_exact_commit_and_private_remote(self):
        s.create_project('PublishDemo')
        commit='a'*40
        with patch.object(s.subprocess,'check_output',return_value='b'*40+'\n'),patch.object(s.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError,'Branch changed'):
                ops['publish_new_github'](None,'PublishDemo','harness/review',commit,'owner/new-repo')
            run.assert_not_called()
        with patch.object(s.shutil,'which',return_value='/usr/bin/gh'),patch.object(s.subprocess,'check_output',side_effect=[commit+'\n',json.dumps({'nameWithOwner':'owner/new-repo','visibility':'PUBLIC'})]),patch.object(s.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError,'privacy mismatch'):
                ops['publish_new_github'](None,'PublishDemo','harness/review',commit,'owner/new-repo')
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0],['/usr/bin/gh','repo','create','owner/new-repo','--private'])
        with patch.object(s.shutil,'which',return_value='/usr/bin/gh'),patch.object(s.subprocess,'check_output',side_effect=[commit+'\n',json.dumps({'nameWithOwner':'owner/new-repo','visibility':'PRIVATE'})]),patch.object(s.subprocess,'run') as run:
            self.assertEqual(ops['publish_new_github'](None,'PublishDemo','harness/review',commit,'owner/new-repo'),'owner/new-repo')
            self.assertEqual(run.call_count,2)
            argv=run.call_args.args[0]
            self.assertEqual(argv[-1],commit+':refs/heads/main')
            self.assertNotIn('--force',argv)

if __name__=='__main__':unittest.main()
