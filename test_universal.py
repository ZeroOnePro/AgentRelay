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


    def test_generic_runtime_profile_non_java_and_registration(self):
        s.create_project('NovelStack')
        home=Path(self.tmp.name)/'home'
        runtime=home/'.local/share/wsl-dev-harness-runtime/NovelStack/custom-1'
        (runtime/'bin').mkdir(parents=True)
        exe=runtime/'bin'/'custom-tool';exe.write_text('#!/bin/sh\nexit 0\n');exe.chmod(0o700)
        spec=Path(self.tmp.name)/'profile.json'
        spec.write_text(json.dumps({'bins':['bin'],'executables':['custom-tool'],'env':{'CUSTOM_HOME':'/toolchains/custom-1'}}))
        with patch.object(s.Path,'home',return_value=home):
            result=ops['register_runtime_profile']('NovelStack','custom-1',str(spec))
            self.assertFalse(result['restart_required'])
            mounts,env,tools=s.runtime_profile_args('NovelStack')
            self.assertIn('/toolchains/custom-1',mounts)
            self.assertIn('CUSTOM_HOME',env)
            self.assertEqual(tools,['custom-tool'])
            self.assertEqual(s.runtime_inventory('NovelStack')['profiles'],['custom-1'])
            for invalid in [{'bins':['../escape']},{'bins':['bin'],'executables':['nonexistent']},{'env':{'PATH':'/tmp/evil'}},{'env':{'CUSTOM_HOME':'/home/other'}}]:
                with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                    s.runtime_profile_args('NovelStack',{'custom-1':invalid})
            exe.unlink();exe.symlink_to('/usr/bin/python3')
            with self.assertRaises(ValueError):s.runtime_profile_args('NovelStack')

    def test_reviewed_source_policy_is_not_language_specific(self):
        p=self.root/'Src';p.mkdir();(p/'lib').mkdir()
        rel='lib/ApiCredentials.ts'
        source=p/rel;source.write_text('export interface ApiCredentials {}')
        h=s.digest(source.read_bytes())
        s.snapshot(p,self.root/'approved',reviewed_sources={rel:h})
        self.assertEqual((self.root/'approved'/rel).read_text(),source.read_text())
        self.assertFalse(s.reviewed_source_path('.ssh/ApiCredentials.ts'))
        self.assertFalse(s.reviewed_source_path('lib/secrets.txt'))
        self.assertFalse(s.reviewed_source_path('lib/id_rsa.py'))
        self.assertFalse(s.reviewed_source_path('lib/credentials.pem'))
        self.assertFalse(s.reviewed_source_path('../ApiCredentials.ts'))

    def test_capability_dispatch_is_explicit_and_stable(self):
        s.create_project('Demo')
        catalog=s.capability_catalog()
        self.assertEqual(catalog['contract_version'],1)
        self.assertIn('workflow.start',{x['name'] for x in catalog['capabilities']})
        self.assertEqual(s.invoke_capability('workspace.list',{}),['Demo'])
        self.assertEqual(s.invoke_capability('runtime.inventory',{'project':'Demo'})['executables'],[])
        for name,args in [('__import__',{}),('os.system',{}),('workspace.profile',{'project':'Demo','extra':True}),('workspace.profile',{})]:
            with self.subTest(name=name,args=args),self.assertRaises(ValueError):s.invoke_capability(name,args)

    def test_workflow_dag_executes_ready_steps_and_blocks_dependents(self):
        s.create_project('Demo')
        steps=[{'id':'A','commands':[['python3','-V']]},{'id':'B','commands':[['python3','-V']]},
               {'id':'C','commands':[['python3','-V']],'depends_on':['A']},
               {'id':'D','commands':[['python3','-V']],'depends_on':['B']}]
        with patch.object(s.shutil,'which',return_value='/usr/bin/bwrap'):
            plan=s.workflow_plan('Demo',steps)
        wid='f'*32
        s.workflow_save({'id':wid,'project':'Demo','status':'running','goal':'test','steps':plan})
        ids=iter(['a'*32,'b'*32,'c'*32])
        def submit(project,commands,*args):
            jid=next(ids);s.JOBS[jid]={'id':jid,'project':project,'status':'queued'}
            return s.JOBS[jid]
        with patch.object(s,'run_pipeline',side_effect=submit):
            out=s.workflow_tick(wid)
            self.assertEqual([x['status'] for x in out['steps']],['submitted','submitted','pending','pending'])
            s.JOBS['a'*32]['status']='succeeded';s.JOBS['b'*32]['status']='failed'
            out=s.workflow_tick(wid)
            self.assertEqual([x['status'] for x in out['steps']],['succeeded','failed','submitted','blocked'])
            s.JOBS['c'*32]['status']='succeeded'
            self.assertEqual(s.workflow_tick(wid)['status'],'failed')
        self.assertEqual(s.workflow_list('Demo')[0]['id'],wid)

    def test_workflow_restart_preserves_evidence_no_replay(self):
        s.create_project('Demo');wid='e'*32
        jid='a'*32;s.JOBS[jid]={'id':jid,'project':'Demo','status':'interrupted'}
        s.workflow_save({'id':wid,'project':'Demo','status':'running','steps':[{'id':'A','status':'submitted','job_id':jid},{'id':'B','status':'pending'}]})
        with patch.object(s,'run_pipeline') as run:
            s.recover_workflows()
            run.assert_not_called()
        result=s.workflow_get(wid)
        self.assertEqual(result['status'],'interrupted')
        self.assertEqual(result['steps'][0]['status'],'interrupted')
        self.assertEqual(result['steps'][1]['status'],'pending')

if __name__=='__main__':unittest.main()
