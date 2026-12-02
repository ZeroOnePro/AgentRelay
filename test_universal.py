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
                       patch.object(s,'CONFIG',{}),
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


    def drive_execution(self, task_id, timeout=10):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            s.execution_tick(task_id)
            execution = s.get_task(task_id)['execution']
            if execution['state'] in s.EXECUTION_TERMINAL:
                return execution
            time.sleep(.05)
        self.fail('Execution did not reach a terminal state')


        cmd = [['python3', '-c', 'assert 2 + 2 == 4']]
        with patch.object(s, 'agent_policy', return_value={'provider': 'openai', 'model': 'test'}), \
             patch.object(s, 'agent_model', return_value={'action': 'finish'}), \
             patch.object(s, 'model_runtime_result'), patch.object(s, 'admission_capacity', return_value=1):
            first = s.invoke_capability('task.execute', {'project': 'Demo', 'goal': 'Verify a change',
                                                          'idempotency_key': 'agent', 'runner': 'agent', 'acceptance': cmd})
            e = self.drive_execution(first['id'])
            self.assertEqual(e['state'], 'SUCCEEDED', e)
            self.assertEqual(s.agent_status(e['agent_id'])['execution_task_id'], first['id'])
            job_id = e['acceptance_evidence']['acceptance']['job_id']
            self.assertEqual(s.get_job_status(job_id)['exit_code'], 0)
            self.assertIn('VERIFYING', [event['state'] for event in e['events']])

    def test_codex_only_rejects_unstructured_agent(self):
        s.create_project('Demo')
        for cfg in ({},{'codex_backend':{'enabled':True}}):
            with patch.object(s,'CONFIG',cfg):
                with self.assertRaisesRegex(ValueError,'GPT structured work order required'):
                    s.agent_start('Demo','Unstructured request',[['true']])
                with self.assertRaisesRegex(ValueError,'GPT structured work order required'):
                    s.execute_task('Demo','Unstructured request','legacy','agent',acceptance=[['true']])
        for name in ('agent_worker','agent_model','agent_dispatch','agent_tools','_agent_start'):
            self.assertFalse(hasattr(s,name))


        with patch.object(s,'CONFIG',{'codex_backend':{'enabled':True}}):
            with self.assertRaisesRegex(ValueError,'GPT structured work order required'):
                s._agent_start('Demo','Unstructured legacy request',[['true']],24,900,[],required_outputs=[])

    def test_execution_recovers_unlinked_reservation_and_never_runs_checklist(self):
        s.create_project('Demo')
        checklist = s.create_task('Demo', 'Verify a change', ['legacy acceptance'])
        steps = [{'id': 'verify', 'commands': [['true']]}]
        call = ('Demo', checklist['goal'], 'legacy-reconnect', 'workflow')
        task = s.execute_task(*call, workflow=steps, acceptance_steps=['verify'], task_id=checklist['id'])
        with patch.object(s, 'execution_dispatch'):
            s.execution_tick(task['id'])
        queued = s.get_task(task['id'])['execution']
        self.assertEqual(queued['state'], 'QUEUED')
        self.assertFalse(s.workflow_path(queued['workflow_id']).exists())
        replay = s.execute_task(*call, workflow=steps, acceptance_steps=['verify'], task_id=checklist['id'])
        self.assertEqual(replay['execution']['workflow_id'], queued['workflow_id'])
        with self.assertRaises(ValueError):
            s.execute_task(*call, workflow=[{'id': 'verify', 'commands': [['false']]}],
                           acceptance_steps=['verify'], task_id=checklist['id'])
        other = s.create_task('Demo', 'just a checklist', ['do this'])
        self.assertNotIn('execution', s.get_task(other['id']))
        with patch.object(s.threading.Thread, 'start'):
            s.execution_tick(task['id'])
        self.assertTrue(s.workflow_path(queued['workflow_id']).is_file())
        self.assertEqual(s.workflow_get(queued['workflow_id'])['execution_task_id'], task['id'])
        s.WORKFLOW_THREADS.pop(queued['workflow_id'])

    def test_execution_workflow_uses_exit_status_and_hashes(self):
        s.create_project('Demo')
        for label, code, expected_hash, good in (
                ('pass', 'open("receipt.txt","w").write("ok")',
                 s.digest(b'ok'), True),
                ('bad-hash', 'open("receipt.txt","w").write("wrong")',
                 s.digest(b'ok'), False),
                ('missing', 'pass', s.digest(b'ok'), False),
                ('exit', 'raise SystemExit(3)', s.digest(b'ok'), False)):
            with self.subTest(label=label), patch.object(s, 'admission_capacity', return_value=1):
                task = s.execute_task('Demo', 'Verify candidate', label, 'workflow',
                                      workflow=[{'id': 'verify', 'commands': [['python3', '-c', code]]}],
                                      acceptance_steps=['verify'],
                                      outputs=[{'step': 'verify', 'path': 'receipt.txt', 'sha256': expected_hash}])
                e = self.drive_execution(task['id'])
                self.assertEqual(e['state'], 'SUCCEEDED' if good else 'ESCALATED', e)
                if good:
                    self.assertEqual(e['acceptance_evidence']['verify']['outputs'][0]['sha256'], expected_hash)
                else:
                    self.assertNotIn('acceptance_evidence', e)
                    self.assertEqual(s.supervisor_handoff(task['id'])['task_id'], task['id'])
                    self.assertTrue(any(item.get('task_id') == task['id'] for item in s.supervisor_pending()['items']))

    def test_execution_failures_and_explicit_user_wait(self):
        s.create_project('Demo')
        plan=dict(runner='workflow',workflow=[{'id':'verify','commands':[['true']]}],acceptance_steps=['verify'])
        waiting=s.execute_task('Demo','Check evidence','wait',**plan,wait_for_user='Local input needed')
        with patch.object(s,'workflow_create') as start:
            self.assertEqual(self.drive_execution(waiting['id'])['state'],'BLOCKED')
            s.execution_tick(waiting['id'])
            start.assert_not_called()
        failed=s.execute_task('Demo','Check evidence','provider',**plan)
        with patch.object(s,'workflow_create',side_effect=ValueError('Worker unavailable')):
            self.assertEqual(self.drive_execution(failed['id'])['state'],'ESCALATED')
        self.assertEqual(s.supervisor_handoff(failed['id'])['reason'],'Worker unavailable')


        waiting = s.execute_task('Demo', 'Check evidence', 'wait', 'agent', acceptance=[['true']],
                                 wait_for_user='Local input needed')
        with patch.object(s, '_agent_start') as start:
            self.assertEqual(self.drive_execution(waiting['id'])['state'], 'BLOCKED')
            s.execution_tick(waiting['id'])
            start.assert_not_called()
        failed = s.execute_task('Demo', 'Check evidence', 'provider', 'agent', acceptance=[['true']])
        with patch.object(s, '_agent_start', side_effect=ValueError('Model unavailable')):
            self.assertEqual(self.drive_execution(failed['id'])['state'], 'ESCALATED')
        self.assertEqual(s.supervisor_handoff(failed['id'])['reason'], 'Model unavailable')
        self.assertFalse(s.supervisor_handoff(failed['id'])['automatic_gpt_callback'])

    def test_execution_recovers_dead_workflow_and_retains_evidence(self):
        s.create_project('Demo')
        task = s.execute_task('Demo', 'Check evidence', 'crash', 'workflow',
                              workflow=[{'id': 'check', 'commands': [['true']]}], acceptance_steps=['check'])
        with patch.object(s.threading.Thread, 'start'):
            s.execution_tick(task['id'])
        old = s.get_task(task['id'])['execution']['workflow_id']
        s.recover_workflows()
        s.execution_tick(task['id'])
        self.assertEqual(s.get_task(task['id'])['execution']['state'], 'INTERRUPTED')
        s.WORKFLOW_THREADS.pop(old)
        next_attempt = s.resume_task_execution(task['id'])
        self.assertEqual(next_attempt['execution']['history'][0]['workflow_id'], old)
        with patch.object(s.threading.Thread, 'start'):
            s.execution_tick(task['id'])
        reserved = s.get_task(task['id'])['execution']['workflow_id']
        s.WORKFLOW_THREADS.pop(reserved)
        self.assertNotEqual(reserved, old)
        self.assertEqual(self.drive_execution(task['id'])['state'], 'INTERRUPTED')

    def test_execution_preserves_queue_during_deployment(self):
        s.create_project('Demo')
        task = s.execute_task('Demo', 'Check evidence', 'drain', 'workflow',
                              workflow=[{'id': 'check', 'commands': [['true']]}], acceptance_steps=['check'])
        marker = self.state/'deployment-drain.json'
        marker.write_text('{}')
        s.execution_tick(task['id'])
        execution = s.get_task(task['id'])['execution']
        self.assertEqual(execution['state'], 'QUEUED')
        self.assertFalse(s.workflow_path(execution['workflow_id']).exists())
        marker.unlink()
        with patch.object(s.threading.Thread, 'start'):
            s.execution_tick(task['id'])
        self.assertTrue(s.workflow_path(execution['workflow_id']).is_file())
        s.WORKFLOW_THREADS.pop(execution['workflow_id'])


    def test_fifa_lan_binds_request_to_device_and_artifact_without_replaying(self):
        match = {'udid': 'A' * 40}
        config = {'device_hash': '1' * 64}
        path = 'HarnessOutputs/FIFA16_Offline_Test136_NativePerf.ipa'
        with patch.object(s, 'fifa_lan_policy', return_value=(match, config, {})), \
             patch.object(s.threading.Thread, 'start') as start:
            first = s.fifa_lan_install_start('fifa16', path, '2' * 64)
            try:
                replay = s.fifa_lan_install_start('fifa16', path, '2' * 64)
                self.assertEqual(replay['id'], first['id'])
                self.assertEqual(replay['stage'], 'QUEUED')
                start.assert_called_once()
                with self.assertRaises(ValueError):
                    s.fifa_lan_install_start('Demo', path, '2' * 64)
                with self.assertRaises(ValueError):
                    s.fifa_lan_install_start('fifa16', '../' + path, '2' * 64)
            finally:
                s.IOS_INSTALL_ACTIVE = False
                s.IOS_LOCK.release()
            s.fifa_lan_recover()
            interrupted = s.fifa_lan_install_start('fifa16', path, '2' * 64)
            self.assertEqual(interrupted['status'], 'interrupted')
            self.assertEqual(interrupted['previous_stage'], 'QUEUED')
            start.assert_called_once()

    def test_fifa_lan_queues_release_candidate(self):
        path = 'HarnessOutputs/FIFA16_Offline_ReleaseCandidate_138.ipa'
        device = {'udid': 'A' * 40}
        config = {'device_hash': 'a' * 64}
        with patch.object(s, 'fifa_lan_policy', return_value=(device, config, {})), \
             patch.object(s.threading.Thread, 'start') as start:
            for bad in (path.replace('138.ipa', '138_extra.ipa'), path.replace('_138', '_x'),
                        path.replace('HarnessOutputs/', 'Downloads/')):
                with self.assertRaisesRegex(ValueError, 'Only an exact FIFA'):
                    s.fifa_lan_install_start('fifa16', bad, '3' * 64)
            record = s.fifa_lan_install_start('fifa16', path, '3' * 64)
            try:
                self.assertEqual(record['test_version'], 138)
                self.assertEqual(record['path'], path)
                start.assert_called_once()
            finally:
                s.IOS_INSTALL_ACTIVE = False
                s.IOS_LOCK.release()

    def test_fifa_lan_rejects_host_exit_without_verified_receipt(self):
        device = {'udid': 'A' * 40}
        config = {'host': '172.30.1.30'}
        tools = {'windows_python': Path('/mnt/c/Python/python.exe'), 'host_worker': Path('/approved/worker.py')}
        with patch.object(s, 'fifa_lan_wslpath', side_effect=str), patch.object(s, 'ios_install_run_tool') as invoke:
            def fake_run(cmd, work, seconds, output, env, payload):
                req = json.loads(payload)
                self.assertEqual(req, {'action': 'upgrade', 'host': config['host'], 'udid': device['udid'],
                                       'ipa': '/private/signed.ipa', 'sha256': 'b' * 64})
                output(json.dumps({'stage': 'COMPLETED', 'upgrade_confirmed': True}))
                return 0
            invoke.side_effect = fake_run
            with self.assertRaisesRegex(ValueError, 'no verified completion receipt'):
                s.fifa_lan_host_call(device, config, tools, Path('/private'), lambda *args: None,
                                     Path('/private/signed.ipa'), 'b' * 64)
            self.assertEqual(invoke.call_args.args[0], ['/mnt/c/Python/python.exe', '-I', '-u', '/approved/worker.py'])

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
        self.assertNotIn('--globalconfig=/dev/null',argv[2])
        self.assertIn("user_config=root/'user.npmrc'",argv[2])
        self.assertIn("global_config=root/'global.npmrc'",argv[2])
        self.assertIn("NPM_CONFIG_OFFLINE='true'",argv[2])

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

    def test_old_npm_bundle_auto_repairs_exact_manifest_only(self):
        s.create_project('Repair')
        root=self.root/'Repair'
        (root/'package.json').write_text('{}')
        (root/'package-lock.json').write_text('{"lockfileVersion":3,"packages":{"":{}}}')
        old=s.request_dependency_bundle('Repair','npm')
        folder=s.dependency_folder(old['id'])
        old.pop('bundle_revision',None)
        old['status']='ready'
        s.write_build_record(folder,old)
        repair=s.request_dependency_bundle('Repair','npm')
        self.assertNotEqual(repair['id'],old['id'])
        self.assertEqual(repair['repair_of'],old['id'])
        self.assertEqual(repair['bundle_revision'],s.NPM_BUNDLE_REVISION)
        self.assertTrue(s.dependency_auto_authorized(repair))
        self.assertEqual(s.request_dependency_bundle('Repair','npm')['id'],repair['id'])
        modified=dict(repair,manifest_hashes={'package.json':'0'*64})
        self.assertFalse(s.dependency_auto_authorized(modified))
        (root/'package.json').write_text('{"changed":true}')
        new=s.request_dependency_bundle('Repair','npm')
        self.assertFalse(s.dependency_auto_authorized(new))
        self.assertNotIn('repair_of',new)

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


    def test_npm_preparation_runtime_uses_local_project_node(self):
        s.create_project('NodeProject')
        home=Path(self.tmp.name)/'npm-home'
        root=home/'.local/share/wsl-dev-harness-runtime/NodeProject/node24'
        (root/'bin').mkdir(parents=True)
        for name in ('node','npm'):
            exe=root/'bin'/name
            exe.write_text('#!/bin/sh\nexit 0\n')
            exe.chmod(0o700)
        spec=Path(self.tmp.name)/'npm-profile.json'
        spec.write_text(json.dumps({'bins':['bin'],'executables':['node','npm'],'env':{}}))
        with patch.object(s.Path,'home',return_value=home):
            ops['register_runtime_profile']('NodeProject','node24',str(spec))
            npm, path=s.npm_preparation_runtime('NodeProject')
            self.assertEqual(npm,str(root/'bin/npm'))
            self.assertEqual(path.split(':')[0],str(root/'bin'))
            self.assertEqual(s.npm_preparation_runtime(None),('/usr/bin/npm',s.DEPENDENCY_FETCH_ENV['PATH']))
            (root/'bin/npm').unlink()
            (root/'bin/npm').symlink_to('/usr/bin/python3')
            with self.assertRaises(ValueError):s.npm_preparation_runtime('NodeProject')

    def test_npm_prepare_failure_reports_safe_category(self):
        self.assertEqual(s.dependency_failure_code(ValueError('Native npm dependency missing after offline install: arbitrary details')),'NPM_NATIVE_INSTALL_MISSING')
        self.assertEqual(s.dependency_failure_code(ValueError('private error detail')),'VALIDATION_FAILED')
        self.assertEqual(s.dependency_failure_code(subprocess.CalledProcessError(1,['private'])),'COMMAND_FAILED')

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


    def test_agent_local_provider_scope_and_compact_report(self):
        s.create_project('Demo');s.create_project('Other')
        config={'codex_backend':{'enabled':True},'model_agent':{'enabled':True,'provider':'ollama','model':'qwen3.6:35b-a3b-coding','projects':['Demo'],'allow_source_writes':True}}
        with patch.object(s,'CONFIG',config),patch.dict(s.os.environ,{},clear=True):
            self.assertTrue(s.agent_available())
            self.assertEqual(s.agent_policy('Demo')['provider'],'ollama')
            with self.assertRaises(ValueError):s.agent_policy('Other')
            config['model_agent']['provider']='openai'
            with self.assertRaisesRegex(ValueError,'local Ollama'):s.agent_policy('Demo')
            r={'id':'a'*32,'project':'Demo','jobs':[],'history':[],'write_paths':['app.py'],'changes':{},'status':'blocked'}
            s.agent_save(r)
            self.assertTrue(s.agent_report(r['id'])['review_required'])


        config={'model_agent':{'enabled':True,'provider':'ollama','model':'qwen3.6:35b-a3b-coding','projects':['Demo'],'allow_source_writes':True}}
        source=self.root/'Demo'/'app.py';source.write_text('answer = 1\n')
        before=s.digest(source.read_bytes())
        with patch.object(s,'CONFIG',config),patch.dict(s.os.environ,{},clear=True):
            self.assertTrue(s.agent_available())
            cfg=s.agent_policy('Demo')
            with self.assertRaises(ValueError):s.agent_policy('Other')
            r={'id':'a'*32,'project':'Demo','jobs':[],'history':[],'write_paths':['app.py'],'changes':{},'status':'blocked'}
            out=s.agent_dispatch(r,'patch',{'path':'app.py','expected_sha256':before,'old':'answer = 1','new':'answer = 2'},cfg)
            self.assertEqual(source.read_text(),'answer = 2\n')
            self.assertEqual(r['changes']['app.py'],{'before':before,'after':out['sha256']})
            for name,args in [('file.write',{'path':'outside.py','expected_sha256':'NEW','text':'bad'}),('job.logs',{'job_id':'b'*32}),('deployment.request',{}),('file.list',{'project':'Other'}),('patch',{'path':'app.py','expected_sha256':before,'old':'answer = 2','new':'bad'})]:
                with self.subTest(name=name),self.assertRaises(ValueError):s.agent_dispatch(r,name,args,cfg)
            with self.assertRaises(ValueError):s.agent_dispatch(r,'patch',{'path':'app.py','expected_sha256':out['sha256'],'old':'answer = 2','new':'bad'},cfg,True)
            s.agent_save(r)
            self.assertTrue(s.agent_report(r['id'])['review_required'])
            self.assertEqual(s.agent_report(r['id'])['changes']['app.py']['after'],out['sha256'])


        cfg={'provider':'ollama','model':'qwen3.6:35b-a3b-coding','num_ctx':8192}
        response={'done':True,'done_reason':'stop','message':{'content':'{"action":"finish","name":"","arguments":{},"summary":"done"}'},'prompt_eval_count':23,'eval_count':7,'load_duration':100,'prompt_eval_duration':200,'eval_duration':350000000}
        opener=MagicMock();opener.open.return_value.__enter__.return_value.read.return_value=json.dumps(response).encode()
        metrics={}
        with patch('urllib.request.build_opener',return_value=opener):
            got=s.agent_model(cfg,[{'role':'user','content':'test'}],metrics)
        self.assertEqual(got['action'],'finish')
        req=opener.open.call_args.args[0]
        self.assertEqual(req.full_url,'http://127.0.0.1:11434/api/chat')
        self.assertNotIn('Authorization',req.headers)
        data=json.loads(req.data);self.assertEqual(data['options']['num_ctx'],8192);self.assertFalse(data['stream']);self.assertEqual(data['format'],s.agent_decision_schema())
        self.assertEqual(data['options']['num_gpu'],-1)
        self.assertEqual(data['options']['num_thread'],min(4,s.os.cpu_count() or 1))
        self.assertEqual((metrics['input_tokens'],metrics['output_tokens'],metrics['calls']),(23,7,1))
        self.assertEqual(metrics['decode_ns'],350000000)
        self.assertEqual(metrics['load_ns'],100)
        self.assertEqual(metrics['prefill_ns'],200)

    def test_ollama_runtime_options(self):
        self.assertEqual(s.ollama_runtime_options({'num_gpu':-1,'num_thread':4}),{'num_gpu':-1,'num_thread':4})
        self.assertEqual(s.ollama_runtime_options({'num_gpu':12,'num_thread':2}),{'num_gpu':12,'num_thread':2})
        for cfg in ({'num_gpu':-2},{'num_gpu':True},{'num_thread':0},{'num_thread':'4'},{'num_thread':129}):
            with self.subTest(cfg=cfg),self.assertRaises(ValueError):s.ollama_runtime_options(cfg)


        self.assertEqual(s.ollama_runtime_options({'num_gpu':12,'num_thread':2}),{'num_gpu':12,'num_thread':2})
        for cfg in ({'num_gpu':-2},{'num_gpu':True},{'num_thread':0},{'num_thread':'4'},{'num_thread':129}):
            with self.subTest(cfg=cfg),self.assertRaises(ValueError):s.ollama_runtime_options(cfg)
        pin={'digest':'a'*64}
        self.assertNotEqual(s.model_benchmark_key(pin,{'num_thread':2}),s.model_benchmark_key(pin,{'num_thread':4}))
        self.assertNotEqual(s.model_benchmark_key(pin,{'num_gpu':12}),s.model_benchmark_key(pin,{'num_gpu':-1}))


        cfg={'provider':'ollama','model':'local'}
        def record(aid):
            return {'id':aid,'project':'Demo','goal':'fix','status':'running','jobs':[],'history':[],
                    'acceptance':[['python3','-V']],'deadline':s.time.time()+300,'max_steps':5,'cancel_requested':False,'write_paths':[]}
        for status,expected in [('failed','blocked'),('succeeded','succeeded')]:
            r=record(('a' if status=='failed' else 'b')*32);s.agent_save(r)
            def submit(*args):
                jid=s.uuid.uuid4().hex;s.JOBS[jid]={'id':jid,'project':'Demo','status':status};return s.JOBS[jid]
            with patch.object(s,'agent_policy',return_value=cfg),patch.object(s,'agent_messages',return_value=[]),patch.object(s,'agent_model',return_value={'action':'finish','summary':'claimed success'}),patch.object(s,'run_pipeline',side_effect=submit):
                s.agent_worker(r['id'])
            result=s.agent_status(r['id'])
            self.assertEqual(result['status'],expected,result)
            self.assertEqual(len(result['jobs']),3 if status=='failed' else 1)

    def test_agent_exact_scope_and_deadline(self):
        s.create_project('Demo')
        (self.root/'Demo'/'src').mkdir()
        self.assertEqual(s.agent_exact_write_paths('Demo',['src/new.py']),['src/new.py'])
        for paths in (['src'],['.'],['src/missing/new.py'],['src/new.py','src/new.py']):
            with self.subTest(paths=paths),self.assertRaises(ValueError):
                s.agent_exact_write_paths('Demo',paths)
        s.agent_budget(1000,86400)
        for steps,seconds in [(1001,86400),(1000,86401),(True,900),(0,900)]:
            with self.assertRaises(ValueError):s.agent_budget(steps,seconds)


        (self.root/'Demo'/'src').mkdir()
        self.assertEqual(s.agent_exact_write_paths('Demo',['src/new.py']),['src/new.py'])
        for paths in (['src'],['.'],['src/missing/new.py'],['src/new.py','src/new.py']):
            with self.subTest(paths=paths),self.assertRaises(ValueError):
                s.agent_exact_write_paths('Demo',paths)
        s.agent_budget(1000,86400)
        plan=s.execution_plan('Demo','agent',[['python3','-V']],[],[],[],['src/new.py'],[],1000,86400)
        self.assertEqual(plan['max_steps'],1000)
        self.assertEqual(plan['timeout_seconds'],86400)
        for steps,seconds in [(1001,86400),(1000,86401),(True,900),(0,900)]:
            with self.assertRaises(ValueError):s.agent_budget(steps,seconds)
        r={'max_steps':121,'changes':{},'jobs':[]}
        for step in range(121):
            self.assertTrue(s.agent_begin_step(r))
        self.assertFalse(s.agent_begin_step(r))
        self.assertEqual(r['steps_used'],121)
        self.assertEqual([x['step'] for x in r['checkpoints']],[60,120])


        r={'id':'6'*32,'project':'Demo','goal':'verify','status':'running','jobs':[],'history':[],
           'acceptance':[['python3','-V']],'deadline':s.time.time()+300,'max_steps':65,
           'cancel_requested':False,'write_paths':[]}
        s.agent_save(r)
        decisions=[{'action':'tool','name':'file.read','arguments':{'path':'AGENTS.md','offset':i},'summary':'read'} for i in range(61)]
        decisions.append({'action':'finish','name':'','arguments':{},'summary':'done'})
        jid='5'*32;s.JOBS[jid]={'id':jid,'project':'Demo','status':'succeeded'}
        with patch.object(s,'agent_policy',return_value={'provider':'ollama','model':'local'}),patch.object(s,'agent_model',side_effect=decisions),patch.object(s,'agent_messages',return_value=[]),patch.object(s,'agent_dispatch',return_value={'result':'ok'}),patch.object(s,'run_pipeline',return_value=s.JOBS[jid]) as run:
            s.agent_worker(r['id'])
        out=s.agent_status(r['id'])
        self.assertEqual(out['status'],'succeeded',out)
        self.assertEqual(out['steps_used'],62)
        self.assertEqual(out['checkpoints'][0]['step'],60)
        self.assertGreater(out['history_compacted'],0)
        self.assertEqual(out['acceptance_job'],jid)
        run.assert_called_once()


        def decision(path,summary):
            return {'name':'file.read','arguments':{'path':path,'offset':0},'summary':summary}
        for i in range(2):
            for path in ('AGENTS.md','README.md'):
                self.assertIsNone(s.agent_operation_guard(r,decision(path,str(i))))
        for i in range(2):
            for path in ('AGENTS.md','README.md'):
                self.assertEqual(s.agent_operation_guard(r,decision(path,str(i+2))),'redirect')
        self.assertEqual(s.agent_operation_guard(r,decision('AGENTS.md','another summary')),'block')
        self.assertEqual(s.agent_operation_guard(r,{'name':'file.read','arguments':{'path':'AGENTS.md'},'summary':'omitted offset'}),'block')
        s.agent_write_progress(r)
        self.assertIsNone(s.agent_operation_guard(r,decision('AGENTS.md','now fresh')))
        self.assertEqual(r['last_write_step'],10)


        f=self.root/'Demo'/'large.py';f.write_text('a'*6000)
        r={'project':'Demo'}
        d={'action':'tool','name':'file.read','arguments':{'path':'large.py'},'summary':'read'}
        s.agent_record_page(r,s.agent_dispatch(r,'file.read',d['arguments'],{}))
        advanced=s.agent_advance_read(r,d)
        self.assertEqual(advanced['arguments']['offset'],2500)
        s.agent_record_page(r,s.agent_dispatch(r,'file.read',advanced['arguments'],{}))
        eof={**d,'arguments':{'path':'large.py','offset':6000}}
        advanced=s.agent_advance_read(r,eof)
        self.assertEqual(advanced['arguments']['offset'],5000)
        s.agent_record_page(r,s.agent_dispatch(r,'file.read',advanced['arguments'],{}))
        self.assertEqual(s.agent_advance_read(r,d),d)
        f.write_text('b'*6000)
        self.assertEqual(s.agent_advance_read(r,d),d)
        self.assertEqual(r['read_index'],[])
        self.assertEqual(r['source_evidence'],[])

    def test_agent_recovery_scope_requires_new_native_order(self):
        s.create_project('Demo')
        self.assertTrue(s.agent_missing_write_scope('Fix native logic',[]))
        self.assertTrue(s.agent_missing_write_scope('Latest policy: implement push-only collection',[]))
        self.assertFalse(s.agent_missing_write_scope('Verify fix',[]))
        self.assertFalse(s.agent_missing_write_scope('Fix native logic',['app.py']))
        self.assertEqual(s.supervisor_route('Demo','Fix native logic')['route'],'supervisor')
        with self.assertRaisesRegex(ValueError,'structured work order'):
            s.agent_start('Demo','Fix native logic',[['python3','-V']])


        self.assertTrue(s.agent_missing_write_scope('Fix native logic',[]))
        self.assertTrue(s.agent_missing_write_scope('Latest policy: implement push-only collection',[]))
        self.assertFalse(s.agent_missing_write_scope('Verify fix',[]))
        self.assertFalse(s.agent_missing_write_scope('Fix native logic',['app.py']))
        self.assertEqual(s.supervisor_route('Demo','Fix native logic')['route'],'supervisor')
        with patch.object(s,'agent_policy',return_value={'allow_source_writes':True}):
            with self.assertRaisesRegex(ValueError,'exact supervisor-approved write paths'):
                s.agent_start('Demo','Fix native logic',[['python3','-V']])
        r={'history':[],'steps_used':10}
        self.assertTrue(s.agent_replan(r,'first'))
        self.assertTrue(s.agent_replan(r,'second'))
        self.assertFalse(s.agent_replan(r,'third'))
        self.assertEqual(r['steps_used'],10)
        s.agent_write_progress(r)
        self.assertTrue(s.agent_replan(r,'after genuine progress'))

    def test_agent_history_compaction_bounds_persisted_state(self):
        s.create_project('Demo')
        r={'id':'4'*32,'project':'Demo','status':'blocked','jobs':[],
           'history':[{'decision':'read '+str(i),'result':'x'*16000} for i in range(200)]}
        s.agent_save(r)
        out=s.agent_status(r['id'])
        self.assertEqual(len(out['history']),s.AGENT_HISTORY_LIMIT)
        self.assertEqual(out['history_compacted'],160)
        self.assertEqual(len(out['archived_evidence']),128)
        self.assertLess(s.agent_path(r['id']).stat().st_size,2000000)

    def test_historical_agent_cannot_replay(self):
        s.create_project('Demo')
        r={'id':'3'*32,'project':'Demo','goal':'original objective','status':'blocked','history':[],'jobs':[],'acceptance':[['python3','-V']],'write_paths':['app.py']}
        s.agent_save(r)
        with self.assertRaisesRegex(ValueError,'Historical legacy agent cannot resume'):
            s.agent_resume(r['id'],'fix exact scope')
        self.assertEqual(s.agent_status(r['id']),r)
        self.assertTrue(s.agent_report(r['id'])['review_required'])


        (self.root/'Demo'/'src').mkdir()
        r={'id':'3'*32,'project':'Demo','goal':'original objective '*200,
           'status':'blocked','history':[],'jobs':[],'acceptance':[['python3','-V']],
           'write_paths':['src'],'steps_used':120,'max_steps':1000}
        s.agent_save(r)
        self.assertTrue(s.agent_stalled(r))
        s.agent_write_progress(r)
        self.assertFalse(s.agent_stalled(r))
        self.assertFalse(s.agent_stalled({'steps_used':1000,'write_paths':[]}))
        with patch.object(s,'_agent_start',return_value={'id':'resumed'}) as start:
            self.assertEqual(s.agent_resume(r['id'],'fix exact scope',1000,86400,
                                            ['src/new.py'],['src/new.py'])['id'],'resumed')
            self.assertEqual(start.call_args.args[1],r['goal'])
            self.assertEqual(start.call_args.args[2],r['acceptance'])
            self.assertEqual(start.call_args.args[5],['src/new.py'])
            self.assertEqual(start.call_args.kwargs['resume_guidance'],'fix exact scope')


        s.agent_track_write(r,'app.py','before',{'sha256':'after'})
        self.assertEqual(r['last_write_step'],1)
        r['steps_used']=99
        s.agent_track_write(r,'app.py','after',{'sha256':'before'})
        self.assertEqual(r['last_write_step'],1)
        self.assertEqual(r['revisited_write_states'],1)

    def test_agent_recovery_and_log_compaction(self):
        s.create_project('Demo')
        r={'id':'c'*32,'project':'Demo','status':'running','history':[],'jobs':[]};s.agent_save(r)
        s.recover_agents();self.assertEqual(s.agent_status(r['id'])['status'],'interrupted')
        lines=['noise']*100+['ERROR important']+['noise']*100
        out=s.agent_observation('job.logs',{'output':'\n'.join(lines),'next_offset':1000})
        self.assertIn('ERROR important',out['output']);self.assertTrue(out['filtered'])
        self.assertEqual(out['next_offset'],1000)
        self.assertIn('agent.resume',{x['name'] for x in s.capability_catalog()['capabilities']})


    def test_model_discovery_official_links_only_and_tag_ranking(self):
        catalog=b'<a href="/library/newcoder">new</a><a href="/evil/newcoder">bad</a><a href="https://evil.example/library/evil">bad</a>'
        tags=b'<a href="/library/newcoder:latest">latest</a><a href="/library/newcoder:27b-coding-q4_K_M">good</a><a href="/library/newcoder:cloud">cloud</a><a href="/library/newcoder:mlx-q4_K_M">mlx</a><a href="/library/other:27b-q4_K_M">other</a>'
        with patch.object(s,'model_http',side_effect=[catalog,catalog,tags]):
            self.assertEqual(s.model_discover(),['newcoder:27b-coding-q4_K_M','newcoder:latest'])
        with patch.object(s,'model_http',return_value=b'<html>unknown</html>'):
            with self.assertRaises(ValueError):s.model_discover()

    def test_model_manifest_exact_size_and_reject_cloud(self):
        raw=json.dumps({'schemaVersion':2,'config':{'size':100},'layers':[{'mediaType':'application/vnd.ollama.image.model','size':1234,'digest':'sha256:'+'a'*64}]}).encode()
        with patch.object(s,'model_http',return_value=raw):
            pin=s.model_manifest('newcoder:27b-q4_K_M')
            self.assertEqual(pin['size'],1334)
            self.assertEqual(pin['digest'],s.digest(raw))
            for bad in ('example.com/foo:latest','newcoder:cloud','newcoder:mlx','../foo:latest'):
                with self.assertRaises(ValueError):s.model_manifest(bad)
        with patch.object(s,'model_http',return_value=b'{"schemaVersion":2,"layers":[]}'):
            with self.assertRaises(ValueError):s.model_manifest('newcoder:latest')


        def bench(passed,seconds=100,tokens=1000,calls=len(s.MODEL_BENCH_CASES)):
            return {'version':s.MODEL_BENCH_VERSION,'passed':passed,'seconds':seconds,'tokens':tokens,'calls':calls}
        base=bench(names[:-1])
        self.assertTrue(s.model_better(base,bench(names)))
        self.assertTrue(s.model_better(base,bench(names[:-1],79)))
        self.assertTrue(s.model_better(base,bench(names[:-1],100,790)))
        self.assertFalse(s.model_better(base,bench(names[1:],20,100)))
        self.assertFalse(s.model_better(base,bench(names[:-1],90)))
        self.assertFalse(s.model_better(base,bench(names,160)))
        self.assertFalse(s.model_better(base,bench(names,20,0)))
        self.assertFalse(s.model_better(base,bench(names,20,100,7)))


        cfg={'provider':'ollama','model':'candidate:latest'}
        def respond(config,messages,metrics):
            data=json.loads(messages[1]['content'])
            metrics['calls']=metrics.get('calls',0)+1
            metrics['input_tokens']=metrics.get('input_tokens',0)+10
            metrics['output_tokens']=metrics.get('output_tokens',0)+10
            return {'action':'tool','name':'patch','arguments':{'path':'app.py','expected_sha256':data['sha256'],'old':data['source'],'new':'def solve(*args): return 0\n'}}
        with patch.object(s,'model_api',return_value={'capabilities':['completion','tools']}),patch.object(s,'agent_model',side_effect=respond),patch.object(s,'model_bench_execute',return_value=True) as execute:
            result=s.model_benchmark(pin,cfg)
            self.assertEqual(len(result['passed']),len(s.MODEL_BENCH_CASES))
            self.assertEqual(execute.call_count,len(s.MODEL_BENCH_CASES))
        with patch.object(s,'model_api',return_value={'capabilities':['completion','tools']}),patch.object(s,'agent_model',return_value={'action':'finish'}),patch.object(s,'model_bench_execute') as execute:
            result=s.model_benchmark(pin,cfg)
            self.assertEqual(result['passed'],[])
            execute.assert_not_called()


        active={'name':'baseline:latest','digest':'a'*64,'size':1000}
        candidate={'name':'candidate:latest','digest':'b'*64,'size':1100}
        names=[x[0] for x in s.MODEL_BENCH_CASES]
        base={'version':s.MODEL_BENCH_VERSION,'passed':names[:-1],'seconds':100,'tokens':1000,'calls':len(s.MODEL_BENCH_CASES)}
        better={'version':s.MODEL_BENCH_VERSION,'passed':names,'seconds':100,'tokens':1000,'calls':len(s.MODEL_BENCH_CASES)}
        cfg={'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'projects':['Demo'],'auto_update':{'enabled':True,'auto_promote':True}}}
        installed={x['name']:x for x in (active,candidate)}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value=installed),patch.object(s,'model_discover',return_value=[candidate['name']]),patch.object(s,'model_manifest',return_value=candidate),patch.object(s,'model_resources',return_value=True),patch.object(s,'model_benchmark',side_effect=[base,better]),patch.object(s,'model_api',return_value={}):
            s.model_update_once()
            self.assertEqual(s.model_status()['active'],candidate)
            self.assertEqual(s.model_status()['previous'],active)
            self.assertEqual(s.agent_policy('Demo')['model'],candidate['name'])
            self.assertFalse(s.MODEL_UPDATING)
            for _ in range(3):s.model_runtime_result({'provider':'ollama','model_digest':candidate['digest']},False)
            self.assertEqual(s.model_status()['active'],active)
            self.assertFalse(s.model_registry()['rollback_armed'])
            for _ in range(3):s.model_runtime_result({'provider':'ollama','model_digest':active['digest']},False)
            self.assertEqual(s.model_status()['active'],active)
            r=s.model_registry();r['last_check']=0;s.model_registry_save(r)
            s.model_update_once()
            self.assertEqual(s.model_status()['active'],active)
            self.assertEqual(s.model_status()['status'],'unchanged')


        candidate={'name':'candidate:latest','digest':'b'*64,'size':1100}
        names=[x[0] for x in s.MODEL_BENCH_CASES]
        base={'version':s.MODEL_BENCH_VERSION,'passed':names,'seconds':100,'tokens':1000,'calls':len(s.MODEL_BENCH_CASES)}
        bad={'version':s.MODEL_BENCH_VERSION,'passed':names[1:],'seconds':20,'tokens':100,'calls':len(s.MODEL_BENCH_CASES)}
        cfg={'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'auto_update':{'enabled':True,'auto_promote':True}}}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{'running':True}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value={x['name']:x for x in (active,candidate)}) as install,patch.object(s,'model_discover',return_value=[candidate['name']]),patch.object(s,'model_manifest',return_value=candidate),patch.object(s,'model_resources',return_value=True),patch.object(s,'model_benchmark',side_effect=[base,bad]),patch.object(s,'model_api',return_value={}):
            s.model_update_once();install.assert_not_called()
            s.AGENT_THREADS.clear();s.model_update_once()
            self.assertEqual(s.model_status()['active'],active)
            self.assertIsNone(s.model_status()['previous'])
            self.assertEqual(s.model_status()['status'],'unchanged')


        candidate={'name':'candidate:latest','digest':'b'*64,'size':1100}
        cfg={'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'auto_update':{'enabled':True,'auto_promote':True,'max_downloads_per_week':1}}}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value={active['name']:active}),patch.object(s,'model_discover',return_value=[candidate['name']]),patch.object(s,'model_manifest',return_value=candidate),patch.object(s,'model_resources',return_value=True),patch.object(s,'model_benchmark') as bench,patch.object(s,'model_api',return_value={'status':'success'}) as api:
            s.model_update_once()
            self.assertEqual(s.model_status()['active'],active)
            self.assertIn('digest/size mismatch',s.model_status()['reason'])
            bench.assert_not_called()
            self.assertEqual(len(s.model_registry()['downloads']),1)
            r=s.model_registry();r['last_check']=0;s.model_registry_save(r)
            s.model_update_once()
            self.assertEqual(sum(call.args[0]=='/api/pull' for call in api.call_args_list),1)
            self.assertFalse(s.MODEL_UPDATING)

    def test_model_registry_disabled_and_catalog_compatibility(self):
        with patch.object(s,'CONFIG',{'model_agent':{'enabled':True,'provider':'ollama','model':'baseline:latest'}}):
            self.assertFalse(s.model_status()['enabled'])
        self.assertTrue({'model.status','model.rollback'}<={x['name'] for x in s.capability_catalog()['capabilities']})



        source=self.root/'Demo'/'app.py';source.write_text('answer = 1\n')
        cfg={'allow_source_writes':True}
        r={'project':'Demo','write_paths':['app.py'],'jobs':[]}
        tools=s.agent_tools()
        self.assertIn('file.read',tools)
        self.assertNotIn('read',tools)
        self.assertEqual(tools['file.read']['required'],['path'])
        self.assertEqual(s.agent_prompt_tools()['file.read'],{'path':'string','offset':'integer (optional)'})
        self.assertLess(len(json.dumps(s.agent_prompt_tools())),len(json.dumps(tools))//2)
        read=s.agent_dispatch(r,'file.read',{'path':'app.py','offset':1},cfg)
        self.assertEqual(read['text'],'nswer = 1\n')
        self.assertEqual(read['sha256'],s.digest(source.read_bytes()))
        self.assertEqual(s.agent_dispatch(r,'file.read',{'path':'app.py'},cfg,True)['text'],source.read_text())
        for args in ({'path':'app.py','offset':True},{'path':'app.py','unexpected':1},{'path':'../other.py'}):
            with self.assertRaises(ValueError):s.agent_dispatch(r,'file.read',args,cfg)
        with self.assertRaises(ValueError):s.agent_dispatch(r,'read',{'path':'app.py'},cfg)


        candidate={'name':'candidate:latest','digest':'b'*64,'size':1100}
        cfg={'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'auto_update':{'enabled':True,'auto_promote':True}}}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value={active['name']:active}),patch.object(s,'model_discover',return_value=[active['name'],'missing:latest',candidate['name']]),patch.object(s,'model_manifest',side_effect=[ValueError('unavailable'),candidate]),patch.object(s,'model_resources',return_value=False),patch.object(s,'model_api',return_value={}):
            s.model_update_once()
            status=s.model_status()
            self.assertEqual(status['status'],'unchanged')
            self.assertEqual(status['scan']['discovered'],3)
            self.assertEqual(status['scan']['same_or_previous'],1)
            self.assertEqual(status['scan']['manifest_error'],1)
            self.assertEqual(status['scan']['resource_denied'],1)
            self.assertEqual(status['active'],active)



        self.assertEqual(schema['properties']['action']['enum'],['tool','finish','blocked'])
        self.assertEqual(set(schema['required']),{'action','name','arguments','summary'})
        valid={'action':'tool','name':'file.read','arguments':{'path':'app.py'},'summary':''}
        self.assertEqual(s.validate_agent_decision(valid),valid)
        self.assertEqual(s.validate_agent_decision({'action':'finish','name':'','arguments':{},'summary':'done'})['action'],'finish')
        for bad in ({'action':'read','path':'app.py'},
                    {**valid,'action':'read'},
                    {**valid,'name':'read'},
                    {**valid,'arguments':{'path':'app.py','project':'Other'}},
                    {**valid,'arguments':{'path':42}},
                    {**valid,'action':'finish'}):
            with self.subTest(bad=bad),self.assertRaises(ValueError):s.validate_agent_decision(bad)



        candidate={'name':'candidate:27b-q4_K_M','digest':'b'*64,'size':1100}
        names=[x[0] for x in s.MODEL_BENCH_CASES]
        base={'version':s.MODEL_BENCH_VERSION,'passed':names,'seconds':100,'tokens':1000,'calls':len(s.MODEL_BENCH_CASES)}
        bad={'version':s.MODEL_BENCH_VERSION,'passed':names[:-1],'seconds':20,'tokens':100,'calls':len(s.MODEL_BENCH_CASES)}
        config={'model_agent':{'enabled':True,'provider':'ollama','model':active['name'],'auto_update':{'enabled':True,'auto_promote':True}}}
        with patch.object(s,'CONFIG',config),patch.object(s,'AGENT_THREADS',{}),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value={x['name']:x for x in (active,candidate)}),patch.object(s,'model_discover') as discovery,patch.object(s,'model_manifest',return_value=candidate),patch.object(s,'model_resources',return_value=True),patch.object(s,'model_benchmark',side_effect=[base,bad]),patch.object(s,'model_api',return_value={}):
            registry=s.model_registry()
            registry['last_check']=s.time.time()
            s.model_registry_save(registry)
            claim=s.model_update_claim(candidate['name'])
            self.assertTrue(s.MODEL_UPDATING)
            with self.assertRaises(ValueError):s.model_update_claim(candidate['name'])
            s.model_update_execute(*claim,candidate['name'])
            discovery.assert_not_called()
            status=s.model_status()
            self.assertEqual(status['active'],active)
            self.assertEqual(status['status'],'unchanged')
            self.assertEqual(status['phase'],'complete')
            self.assertEqual(status['requested_candidate'],candidate['name'])
            self.assertFalse(s.MODEL_UPDATING)
            with self.assertRaises(ValueError):s.model_update_claim(candidate['name'])

    def test_model_evaluate_requires_local_policy_and_official_tag(self):
        for bad in ('https://evil.example/model','user/model:latest','foo:cloud','foo'):
            with self.assertRaises(ValueError):s.model_evaluate(bad)
        with patch.object(s,'CONFIG',{}):
            with self.assertRaises(ValueError):s.model_evaluate('candidate:latest')
        cfg={'codex_backend':{'enabled':True},'model_agent':{'enabled':True,'provider':'ollama','model':'base:latest','num_ctx':32768,'auto_update':{'enabled':True,'native_rotation':True}}}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'AGENT_THREADS',{'busy':True}):
            with self.assertRaises(ValueError):s.model_evaluate('candidate:latest')
        self.assertIn('model.evaluate',{x['name'] for x in s.capability_catalog()['capabilities']})


    def test_supervisor_routes_high_risk_and_bounded_local(self):
        s.create_project('Demo')
        self.assertEqual(s.supervisor_route('Demo','Add a unit test',['app.py'])['route'],'local')
        self.assertEqual(s.supervisor_route('Demo','Investigate a race condition')['route'],'supervisor')
        self.assertEqual(s.supervisor_route('Demo','원인 불명 간헐적 오류')['route'],'supervisor')
        self.assertEqual(s.supervisor_route('Demo','Implement feature',['app.py'],risks=['cross_module'])['route'],'hybrid')
        with self.assertRaises(ValueError):s.supervisor_route('Demo','x',['../outside'])
        for goal,paths in (('Implement helper',['app.py']),('architecture',[]),('Implement helper',[])):
            self.assertIsNone(s.supervisor_submit('Demo',goal,[['python3','-V']],paths)['agent'])


        self.assertEqual(s.supervisor_route('Demo','Add a unit test',['app.py'])['route'],'local')
        self.assertEqual(s.supervisor_route('Demo','Investigate a race condition')['route'],'supervisor')
        self.assertEqual(s.supervisor_route('Demo','원인 불명 간헐적 오류')['route'],'supervisor')
        self.assertEqual(s.supervisor_route('Demo','Implement feature',['app.py'],risks=['cross_module'])['route'],'hybrid')
        with self.assertRaises(ValueError):s.supervisor_route('Demo','x',['../outside'])
        with patch.object(s,'agent_start',return_value={'id':'local'}) as start:
            self.assertEqual(s.supervisor_submit('Demo','Implement helper',[['python3','-V']],['app.py'])['agent']['id'],'local')
            self.assertIsNone(s.supervisor_submit('Demo','architecture',[['python3','-V']])['agent'])
            self.assertIsNone(s.supervisor_submit('Demo','Implement helper',[['python3','-V']])['agent'])
            self.assertEqual(start.call_count,1)

    def test_supervisor_inbox_handoff_memory_and_resolution(self):
        s.create_project('Demo');s.create_project('Other')
        (self.root/'Demo'/'app.py').write_text('def solve(): return 0\n')
        r={'id':'a'*32,'project':'Demo','goal':'fix solve','status':'blocked','summary':'Three failed acceptance attempts; supervisor review required','acceptance_failures':3,'jobs':[],'history':[{'decision':'finish','result':'failed assertion'}],'acceptance':[['python3','-V']],'write_paths':['app.py'],'created_at':1,'finished_at':2}
        s.agent_save(r)
        self.assertEqual(s.supervisor_inbox('Demo')['items'][0]['reason'],'acceptance_exhausted')
        self.assertEqual(s.supervisor_inbox('Other')['total'],0)
        pack=s.supervisor_handoff(r['id'])
        self.assertIn('def solve',pack['sources'][0]['excerpt'])
        self.assertEqual(pack['attempts'][0]['result'],'failed assertion')
        self.assertEqual(s.context_memory('Demo','solve')['items'][0]['agent_id'],r['id'])
        jid='b'*32;s.JOBS[jid]={'id':jid,'project':'Other','status':'succeeded','created_at':3}
        with self.assertRaises(ValueError):s.supervisor_resolve(r['id'],jid,'reviewed')
        s.JOBS[jid]['project']='Demo';s.JOBS[jid]['created_at']=1
        with self.assertRaises(ValueError):s.supervisor_resolve(r['id'],jid,'reviewed')
        s.JOBS[jid]['created_at']=3
        with self.assertRaises(ValueError):s.supervisor_resolve(r['id'],jid,'unrelated verification')
        with patch.object(s,'run_pipeline',return_value=s.JOBS[jid]) as verify:
            s.supervisor_verify(r['id'])
            verify.assert_called_once_with('Demo',r['acceptance'],300)
        s.supervisor_resolve(r['id'],jid,'reviewed original acceptance')
        self.assertEqual(s.supervisor_inbox('Demo')['total'],0)

    def test_context_search_rank_and_local_semantic_opt_in(self):
        s.create_project('Demo');p=self.root/'Demo'
        (p/'pass_release.py').write_text('def releasePassGauge():\n    return "touch release event"\n')
        (p/'other.py').write_text('def print_report(): return 1\n')
        (p/'secrets.py').write_text('pass gauge release event')
        (p/'link.py').symlink_to(p/'pass_release.py')
        result=s.context_search('Demo','pass gauge release')
        self.assertEqual(result['matches'][0]['path'],'pass_release.py')
        self.assertNotIn('secrets.py',[x['path'] for x in result['matches']])
        self.assertNotIn('link.py',[x['path'] for x in result['matches']])
        with patch.object(s,'CONFIG',{}),self.assertRaises(ValueError):s.context_search('Demo','release',semantic=True)
        cfg={'model_agent':{'provider':'ollama','projects':['Demo'],'embedding_model':'embed:latest'}}
        def api(path,payload,timeout=30):
            if path=='/api/show':return {'capabilities':['embedding']}
            self.assertEqual(path,'/api/embed')
            return {'embeddings':[[1.0,0.0] for _ in payload['input']]}
        with patch.object(s,'CONFIG',cfg),patch.object(s,'MODEL_UPDATING',False),patch.object(s,'model_installed',return_value={'embed:latest':{}}),patch.object(s,'model_api',side_effect=api):
            found=s.context_search('Demo','release',semantic=True)
            self.assertEqual(found['mode'],'lexical_then_local_embedding')
            self.assertEqual(found['matches'][0]['semantic_score'],1.0)


        r={'project':'Demo','delegates':0}
        with patch.object(s,'agent_delegate',return_value={'status':'finish','summary':'review'}) as delegate:
            result=s.agent_dispatch(r,'delegate.batch',{'goals':['inspect API','inspect tests']},{})
            self.assertEqual(result['mode'],'serial_read_only_subagents')
            self.assertEqual(delegate.call_count,2)
            with self.assertRaises(ValueError):s.agent_dispatch(r,'delegate.batch',{'goals':['third']},{})
            with self.assertRaises(ValueError):s.agent_dispatch(r,'delegate.batch',{'goals':['write']},{},True)

    def test_web_e2e_validation_and_sandbox_submission(self):
        s.create_project('Demo')
        steps=[{'action':'fill','selector':'#name','value':'x'},{'action':'click','selector':'#submit'},{'action':'assert_text','selector':'#result','value':'x'}]
        with patch.object(s,'_enqueue',return_value={'id':'job'}) as enqueue:
            self.assertEqual(s.web_e2e('Demo',['python3','-m','http.server','8765'],8765,steps),{'id':'job'})
            cmd=enqueue.call_args.args[1]
            self.assertIn('chromium_sandbox',cmd[2])
            self.assertIn('BROWSER E2E PASS',cmd[2])
            self.assertEqual(json.loads(cmd[3])['steps'],steps)
            for invalid in ([{'action':'eval','selector':'body'}],[{'action':'click','selector':'#x'}],[{'action':'assert_visible','selector':''}]):
                with self.assertRaises(ValueError):s.web_e2e('Demo',['python3','-V'],8765,invalid)
            with self.assertRaises(ValueError):s.web_e2e('Demo',['python3','-V'],8765,steps,path='//evil')


    def test_model_runtime_reports_gpu_and_resident_models(self):
        with patch.object(s,'model_api',return_value={'models':[{'name':'local:latest','size':10,'size_vram':8,'context_length':8192}]}),patch.object(s.subprocess,'check_output',return_value='NVIDIA RTX, 42, 10000, 16000\n'):
            out=s.model_runtime()
            self.assertEqual(out['models'][0]['size_vram'],8)
            self.assertEqual(out['models'][0]['gpu_residency_percent'],80.0)
            self.assertEqual(out['models'][0]['cpu_residency_percent'],20.0)
            self.assertEqual(out['gpu'][0]['utilization_percent'],'42')
            self.assertEqual(out['gpu'][0]['memory_total_mib'],'16000')



        cfg={'provider':'ollama','model':'local'}
        r={'id':'d'*32,'project':'Demo','goal':'inspect','status':'running','jobs':[],'history':[],
           'acceptance':[['python3','-V']],'deadline':s.time.time()+300,'max_steps':6,'cancel_requested':False,'write_paths':[]}
        s.agent_save(r)
        with patch.object(s,'agent_policy',return_value=cfg),patch.object(s,'agent_model',side_effect=s.AgentProtocolError('Invalid argument type')),patch.object(s,'model_runtime_result') as health:
            s.agent_worker(r['id'])
        out=s.agent_status(r['id'])
        self.assertEqual(out['status'],'blocked')
        self.assertEqual(out['failure_counts']['protocol_error'],3)
        self.assertEqual(s.escalation_reason(out),'protocol_exhausted')
        health.assert_not_called()


        cfg={'provider':'ollama','model':'local','allow_source_writes':True}
        r={'id':'e'*32,'project':'Demo','goal':'create test','status':'running','jobs':[],'history':[],
           'acceptance':[['python3','-V']],'deadline':s.time.time()+300,'max_steps':6,'cancel_requested':False,
           'write_paths':['test.py'],'required_outputs':['test.py']}
        s.agent_save(r)
        finish={'action':'finish','name':'','arguments':{},'summary':'done'}
        create={'action':'tool','name':'file.write','arguments':{'path':'test.py','text':'assert True\n','expected_sha256':'NEW'},'summary':''}
        jid='f'*32
        s.JOBS[jid]={'id':jid,'project':'Demo','status':'succeeded'}
        with patch.object(s,'agent_policy',return_value=cfg),patch.object(s,'agent_model',side_effect=[finish,s.AgentProtocolError('Unknown argument'),create,finish]),patch.object(s,'agent_prompt_tools',return_value={}),patch.object(s,'run_pipeline',return_value=s.JOBS[jid]) as run:
            s.agent_worker(r['id'])
        out=s.agent_status(r['id'])
        self.assertEqual(out['status'],'succeeded',out)
        self.assertEqual(out['failure_counts'],{'missing_output':1,'protocol_error':1})
        self.assertEqual((self.root/'Demo'/'test.py').read_text(),'assert True\n')
        self.assertIn('test.py',out['changes'])
        run.assert_called_once()
        with self.assertRaises(ValueError):s.agent_output_requirements('Demo',['test.py'],['other.py'])


        r={'id':'9'*32,'project':'Demo','goal':'fix','status':'running','jobs':[],'history':[],
           'acceptance':[['python3','-V']],'deadline':s.time.time()+300,'max_steps':6,'cancel_requested':False,'write_paths':['app.py']}
        s.agent_save(r);jid='8'*32;s.JOBS[jid]={'id':jid,'project':'Demo','status':'failed'}
        with patch.object(s,'agent_policy',return_value={'provider':'ollama','model':'local'}),patch.object(s,'agent_model',return_value={'action':'finish','summary':'done'}),patch.object(s,'agent_prompt_tools',return_value={}),patch.object(s,'run_pipeline',return_value=s.JOBS[jid]) as run:
            s.agent_worker(r['id'])
        out=s.agent_status(r['id'])
        self.assertEqual(s.escalation_reason(out),'no_progress')
        self.assertEqual(out['failure_counts']['unchanged_after_failure'],2)
        run.assert_called_once()


        cfg={'provider':'ollama','model':'local'}
        opener=MagicMock()
        for content,reason,expected in [('not JSON','stop','complete JSON'),('{"action":"wrong"}','stop','Missing required'),('{}','length','output budget')]:
            response={'done':True,'done_reason':reason,'message':{'content':content},'prompt_eval_count':23,'eval_count':7}
            opener.open.return_value.__enter__.return_value.read.return_value=json.dumps(response).encode()
            metrics={}
            with patch('urllib.request.build_opener',return_value=opener),self.assertRaisesRegex(s.AgentProtocolError,expected):
                s.agent_model(cfg,[{'role':'user','content':'test'}],metrics)
            self.assertEqual(metrics['calls'],1)


    def test_gpu_preference_does_not_change_acceptance_gate(self):
        self.assertTrue(s.model_gpu_fit(12*10**9,{'gpu_candidate_gb':13}))
        self.assertFalse(s.model_gpu_fit(18*10**9,{'gpu_candidate_gb':13}))
        names=[x[0] for x in s.MODEL_BENCH_CASES]
        base={'version':'native-v1','passed':names,'seconds':10,'total':len(names),'calls':len(names)+2,'resume':True}
        worse={**base,'passed':names[:-1],'seconds':1,'gpu_residency_percent':100}
        self.assertFalse(s.CODEX.native_better(base,worse))


        self.assertFalse(s.model_gpu_fit(18*10**9,{'gpu_candidate_gb':13}))
        names=[x[0] for x in s.MODEL_BENCH_CASES]
        base={'version':s.MODEL_BENCH_VERSION,'passed':names,'seconds':10,'tokens':100,'calls':len(names)}
        worse={**base,'passed':names[:-1],'seconds':1,'gpu_residency_percent':100}
        self.assertFalse(s.model_better(base,worse))

    def test_supervisor_metrics_and_context_pack(self):
        s.create_project('Demo')
        (self.root/'Demo'/'app.py').write_text('def calendar_date(): return 1\n')
        r={'id':'7'*32,'project':'Demo','goal':'calendar date','summary':'tested','status':'succeeded','jobs':[],
           'history':[],'metrics':{'calls':4,'input_tokens':1000,'output_tokens':100,'request_bytes':4000},
           'created_at':1,'finished_at':2,'changes':{}}
        s.agent_save(r)
        result=s.supervisor_metrics('Demo')
        self.assertEqual(result['successful_attempts'],1)
        self.assertEqual(result['local_input_tokens'],1000)
        self.assertIsNone(result['gpt_token_savings'])
        pack=s.context_pack('Demo','calendar date')
        self.assertEqual(pack['matches'][0]['path'],'app.py')
        self.assertEqual(pack['history'][0]['agent_id'],r['id'])


    def test_host_broker_scoped_file_transfer_and_denials(self):
        import os
        s.create_project('Demo');s.create_project('Other')
        root=Path(self.tmp.name)/'desktop';root.mkdir()
        (root/'build.ipa').write_bytes(b'fixture')
        (root/'secret.pem').write_text('private')
        (root/'link.txt').symlink_to(root/'build.ipa')
        (root/'folder').mkdir()
        st=root.stat()
        ops['atomic_json'](self.state/'broker-policy.json',{'roots':{'desktop':{'path':str(root),'identity':[st.st_dev,st.st_ino],'projects':['Demo']}},'git':{}})
        listing=s.host_list('Demo','desktop')
        self.assertEqual({x['name'] for x in listing['items']},{'build.ipa','folder'})
        info=s.host_inspect('Demo','desktop','build.ipa')
        h=s.digest(b'fixture');self.assertEqual(info['sha256'],h)
        for args in [('Other','desktop','build.ipa'),('Demo','desktop','../build.ipa'),('Demo','desktop','secret.pem'),('Demo','desktop','build.ipa:stream')]:
            with self.assertRaises((ValueError,OSError)):s.host_inspect(*args)
        with self.assertRaises((ValueError,OSError)):s.host_inspect('Demo','desktop','link.txt')
        with self.assertRaises(ValueError):s.host_import('Demo','desktop','build.ipa','bad.ipa','a'*64)
        self.assertFalse((self.root/'Demo'/'bad.ipa').exists())
        s.host_import('Demo','desktop','build.ipa','build.ipa',h)
        self.assertEqual((self.root/'Demo'/'build.ipa').read_bytes(),b'fixture')
        s.host_export('Demo','desktop','copy.ipa','build.ipa',h)
        self.assertEqual((root/'copy.ipa').read_bytes(),b'fixture')
        with self.assertRaises(FileExistsError):s.host_export('Demo','desktop','copy.ipa','build.ipa',h)
        s.host_create('Demo','desktop','한글 보고.txt','hello')
        self.assertEqual(s.host_read('Demo','desktop','한글 보고.txt')['text'],'hello')

        self.assertIn('host.import',{x['name'] for x in s.capability_catalog()['capabilities']})

    def test_host_broker_local_approval_exact_move_and_delete(self):
        s.create_project('Demo')
        root=Path(self.tmp.name)/'desktop';root.mkdir()
        st=root.stat();ops['atomic_json'](self.state/'broker-policy.json',{'roots':{'desktop':{'path':str(root),'identity':[st.st_dev,st.st_ino],'projects':['Demo']}},'git':{}})
        (root/'trial.txt').write_text('fixture')
        h=s.digest(b'fixture')
        request=s.host_request('Demo','desktop','trial.txt',h,'move','desktop','moved.txt')
        self.assertEqual(request['status'],'approval_required')
        self.assertTrue((root/'trial.txt').exists());self.assertFalse((root/'moved.txt').exists())
        with self.assertRaises(ValueError):ops['approve_broker_request'](request['id'],lambda _:False)
        result=ops['approve_broker_request'](request['id'],lambda _:True)
        self.assertEqual(result['status'],'succeeded');self.assertFalse((root/'trial.txt').exists())
        self.assertEqual((root/'moved.txt').read_text(),'fixture')
        with self.assertRaises(ValueError):ops['approve_broker_request'](request['id'],lambda _:True)
        delete=s.host_request('Demo','desktop','moved.txt',h,'delete')
        (root/'moved.txt').write_text('changed')
        with self.assertRaises(ValueError):ops['approve_broker_request'](delete['id'],lambda _:True)
        self.assertEqual((root/'moved.txt').read_text(),'changed')
        self.assertEqual(s.broker_status_request(delete['id'])['status'],'failed')

    def test_git_broker_fixed_remote_and_approval(self):
        s.create_project('Demo');base=self.root/'Demo';st=base.stat()
        ops['atomic_json'](self.state/'broker-policy.json',{'roots':{},'git':{'Demo':{'repository':'Example/demo','auth':'public','identity':[st.st_dev,st.st_ino]}}})
        args,env,url=s.git_broker_env(s.git_broker_config('Demo'))
        self.assertEqual(url,'https://github.com/Example/demo.git')
        self.assertIn('protocol.ext.allow=never',args);self.assertIn('http.followRedirects=false',args)
        self.assertEqual(env['GIT_CONFIG_GLOBAL'],'/dev/null')
        with self.assertRaises(ValueError):s.git_remote_fetch('Demo','--upload-pack=evil')
        with self.assertRaises(ValueError):s.git_remote_request('Demo','push','main','a'*40)
        head=s.git_inspect('Demo','head')['output'].strip()
        req=s.git_remote_request('Demo','push','main',head)
        self.assertEqual(req['status'],'approval_required')
        self.assertEqual(req['repository'],'Example/demo')
        with patch.object(s,'git_broker_run',return_value='a'*40) as call,patch.object(s,'git_broker_cache',return_value=Path(self.tmp.name)/'bare'):
            out=s.git_remote_fetch('Demo','main')
            self.assertEqual(out['commit'],'a'*40)
            self.assertTrue(out['cache_only'])
            self.assertIn(url,call.call_args_list[0].args[0])
        self.assertEqual(s.git_inspect('Demo','head')['output'].strip(),head)

    def test_git_broker_real_local_fast_forward_without_dirty_overwrite(self):
        s.create_project('Demo');base=self.root/'Demo';st=base.stat()
        ops['atomic_json'](self.state/'broker-policy.json',{'roots':{},'git':{'Demo':{'repository':'Example/demo','auth':'public','identity':[st.st_dev,st.st_ino]}}})
        head=s.git_inspect('Demo','head')['output'].strip()
        # The test runs in an intentionally small /tmp tmpfs; simulate only
        # capacity while exercising actual local Git object transfer and merge.
        cap=patch.object(s.shutil,'disk_usage',return_value=s.shutil._ntuple_diskusage(100*1024**3,20*1024**3,80*1024**3))
        cap.start();self.addCleanup(cap.stop)
        cache=s.git_broker_cache('Demo')
        def git(cwd,*args):
            return subprocess.check_output(['/usr/bin/git','-C',str(cwd),*args],env={**s.ENV,'GIT_AUTHOR_NAME':'Fixture','GIT_AUTHOR_EMAIL':'fixture@localhost','GIT_COMMITTER_NAME':'Fixture','GIT_COMMITTER_EMAIL':'fixture@localhost'},text=True,stderr=subprocess.DEVNULL).strip()
        peer=Path(self.tmp.name)/'peer'
        subprocess.run(['/usr/bin/git','clone','--quiet','--no-tags',str(base),str(peer)],env=s.ENV,check=True)
        (peer/'added.txt').write_text('remote fixture\n')
        git(peer,'add','added.txt');git(peer,'commit','-m','remote fixture')
        oid=git(peer,'rev-parse','HEAD')
        git(cache,'fetch','--no-tags',str(peer),'refs/heads/main:refs/heads/main')
        req=s.git_remote_request('Demo','pull','main',oid,head)
        self.assertEqual(s.git_inspect('Demo','head')['output'].strip(),head)
        (base/'dirty.txt').write_text('preserve')
        with self.assertRaises(ValueError):ops['approve_broker_request'](req['id'],lambda _:True)
        self.assertEqual((base/'dirty.txt').read_text(),'preserve')
        self.assertEqual(s.git_inspect('Demo','head')['output'].strip(),head)
        (base/'dirty.txt').unlink()
        req=s.git_remote_request('Demo','pull','main',oid,head)
        result=ops['approve_broker_request'](req['id'],lambda _:True)
        self.assertEqual(result['result']['head'],oid)
        self.assertEqual((base/'added.txt').read_text(),'remote fixture\n')



    def test_host_broker_replace_requires_approval(self):
        s.create_project('Demo')
        root=Path(self.tmp.name)/'desktop';root.mkdir()
        st=root.stat();ops['atomic_json'](self.state/'broker-policy.json',{'roots':{'desktop':{'path':str(root),'identity':[st.st_dev,st.st_ino],'projects':['Demo']}},'git':{}})
        (root/'trial.txt').write_text('old')
        req=s.host_replace_request('Demo','desktop','trial.txt',s.digest(b'old'),'new')
        self.assertEqual((root/'trial.txt').read_text(),'old')
        out=ops['approve_broker_request'](req['id'],lambda _:True)
        self.assertEqual((root/'trial.txt').read_text(),'new')
        self.assertNotIn('text',out)
        self.assertEqual(out['result']['new_sha256'],s.digest(b'new'))

    def test_git_broker_resolves_only_explicit_conflict_paths(self):
        s.create_project('Demo');base=self.root/'Demo'
        def git(*args,check=True):
            return subprocess.run(['/usr/bin/git','-C',str(base),*args],env={**s.ENV,'GIT_AUTHOR_NAME':'Fixture','GIT_AUTHOR_EMAIL':'fixture@localhost','GIT_COMMITTER_NAME':'Fixture','GIT_COMMITTER_EMAIL':'fixture@localhost'},text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=check)
        (base/'a.txt').write_text('base\n');git('add','a.txt');git('commit','-m','base')
        git('checkout','-b','other');(base/'a.txt').write_text('other\n');git('commit','-am','other')
        git('checkout','main');(base/'a.txt').write_text('main\n');git('commit','-am','main')
        self.assertNotEqual(git('merge','other',check=False).returncode,0)
        self.assertEqual(s.git_conflicts('Demo')['paths'],['a.txt'])
        head=s.git_inspect('Demo','head')['output'].strip()
        with self.assertRaises(ValueError):s.git_resolve_request('Demo',[{'path':'a.txt','expected_sha256':s.read_file('Demo','a.txt')['sha256']}],head)
        (base/'a.txt').write_text('combined\n');(base/'unrelated.txt').write_text('preserve')
        req=s.git_resolve_request('Demo',[{'path':'a.txt','expected_sha256':s.digest(b'combined\n')}],head)
        self.assertEqual(s.git_conflicts('Demo')['paths'],['a.txt'])
        result=ops['approve_broker_request'](req['id'],lambda _:True)
        self.assertEqual(result['result']['remaining_conflicts'],[])
        self.assertIn('?? unrelated.txt',s.git_inspect('Demo','status')['output'])
        self.assertEqual(s.git_inspect('Demo','head')['output'].strip(),head)



    def test_host_input_staging_independent_of_snapshot_exclusions(self):
        import threading
        s.create_project('Demo');s.create_project('Other')
        root=Path(self.tmp.name)/'desktop';root.mkdir()
        (root/'base.ipa').write_bytes(b'ipa fixture')
        (root/'base.verification.json').write_text('{"fixture":true}')
        st=root.stat()
        ops['atomic_json'](self.state/'broker-policy.json',{'roots':{'desktop':{'path':str(root),'identity':[st.st_dev,st.st_ino],'projects':['Demo']}},'git':{}})
        inputs=[{'root':'desktop','path':name,'label':name,'expected_sha256':s.digest((root/name).read_bytes())} for name in ('base.ipa','base.verification.json')]
        base=self.root/'Demo';(base/'outputs').mkdir();(base/'outputs'/'base.ipa').write_bytes(b'excluded')
        snap=Path(self.tmp.name)/'snapshot';s.snapshot(base,snap,['outputs'])
        self.assertFalse((snap/'outputs').exists())
        stage=Path(self.tmp.name)/'job-inputs'
        with patch.object(s.shutil,'disk_usage',return_value=s.shutil._ntuple_diskusage(100*1024**3,20*1024**3,80*1024**3)):
            mounts=s.stage_host_job_inputs('Demo',inputs,stage,threading.Event())
            self.assertEqual(mounts,['--ro-bind',str(stage/'base.ipa'),'/inputs/base.ipa','--ro-bind',str(stage/'base.verification.json'),'/inputs/base.verification.json'])
            self.assertEqual((stage/'base.ipa').read_bytes(),b'ipa fixture')
            self.assertEqual((stage/'base.ipa').stat().st_mode&0o777,0o400)
            self.assertEqual((stage/'base.verification.json').read_text(),'{"fixture":true}')
            with self.assertRaises(ValueError):s.stage_host_job_inputs('Demo',[{**inputs[0],'expected_sha256':'a'*64}],Path(self.tmp.name)/'bad',threading.Event())
            self.assertFalse((Path(self.tmp.name)/'bad'/'base.ipa').exists())
            cancelled=threading.Event();cancelled.set()
            with self.assertRaises(InterruptedError):s.stage_host_job_inputs('Demo',inputs,Path(self.tmp.name)/'cancelled',cancelled)
        with self.assertRaises(ValueError):s.validate_host_job_inputs('Other',inputs)
        with self.assertRaises(ValueError):s.validate_host_job_inputs('Demo',[inputs[0],inputs[0]])
        with self.assertRaises(ValueError):s.validate_host_job_inputs('Demo',[{**inputs[0],'path':'../base.ipa'}])
        with patch.object(s,'_enqueue',return_value={'id':'fixture'}) as enq:
            self.assertEqual(s.run_with_host_inputs('Demo',inputs,[['python3','-V']]),{'id':'fixture'})
            self.assertEqual(enq.call_args.kwargs['host_inputs'],inputs)

        self.assertIn('job.run_with_host_inputs',{x['name'] for x in s.capability_catalog()['capabilities']})



    def test_ios_scope_and_syslog_filter(self):
        self.create_ios_fixture()

        with self.assertRaises(ValueError):s.ios_status('Other')
        with self.assertRaises(ValueError):s.ios_syslog('Demo',seconds=16)
        with patch.object(s,'ios_tool',side_effect=lambda name:'/usr/bin/'+name),patch.object(s,'ios_capture',side_effect=[(b'a'*40+b'\n','exit',0),(b'','exit',0),(b'Nov 28 12:00:01 fifa[123] <Notice>: loading\nNov 28 12:00:02 Mail[7] <Notice>: private\nNov 28 12:00:03 fifa[123] partial','duration',-9)]) as cap:
            got=s.ios_syslog('Demo')
            self.assertEqual(got['lines'],1)
            self.assertIn('loading',got['log'])
            self.assertNotIn('private',got['log'])
            self.assertNotIn('partial',got['log'])
            self.assertEqual(cap.call_args.args[0],['/usr/bin/idevicesyslog','-u','a'*40,'-p','fifa','-x'])
        self.assertTrue(s.ios_crash_matches(b'{"app_name":"fifa"}\n{}','fifa'))
        self.assertFalse(s.ios_crash_matches(b'{"app_name":"Mail"}\n{}','fifa'))

    def create_ios_fixture(self):
        s.create_project('Demo');s.create_project('Other')
        ops['register_ios_device']('Demo','a'*40,'fifa')
        self.assertEqual(s.ios_policy('Demo')['process'],'fifa')

    def test_ios_unfiltered_crashes_refused(self):
        self.create_ios_fixture()
        with patch.object(s,'ios_connection',return_value={'status':'ready'}),patch.object(s,'ios_tool',return_value='/usr/bin/idevicecrashreport'),patch.object(s,'ios_capture',return_value=(b'--keep','exit',0)) as cap:
            self.assertEqual(s.ios_crashes('Demo')['status'],'filtered_crash_tool_required')
            cap.assert_called_once()
        self.assertIn('device.ios.crashes',{x['name'] for x in s.capability_catalog()['capabilities']})

    def test_fifa_document_scope_and_ranges(self):
        s.create_project('fifa16')
        ops['register_ios_device']('fifa16','a'*40,'fifa')
        with self.assertRaises(ValueError):s.ios_documents('fifa16','FIFA16_LocalUT.log')
        ops['register_fifa_diagnostics']()
        compile(s.IOS_DOCUMENT_WORKER,'<ios-worker>','exec')
        for project,file,offset in [('Other','FIFA16_LocalUT.log',-1),('fifa16','../private',-1),('fifa16','FIFA16_LocalUT.log',-2)]:
            with self.assertRaises(ValueError):s.ios_documents(project,file,offset)
        raw=json.dumps({'status':'captured','size':4,'offset':0,'next_offset':4,'bytes':4,'text':'test'}).encode()
        with patch.object(s,'ios_connection',return_value={'status':'ready'}),patch.object(s,'ios_capture',return_value=(raw,'exit',0)) as cap:
            got=s.ios_documents('fifa16','FIFA16_LocalUT.log',0,4)
            self.assertEqual(got['text'],'test')
            self.assertEqual(cap.call_args.args[0][-4:],[s.FIFA_DIAGNOSTIC_BUNDLE,'FIFA16_LocalUT.log','0','4'])


    def test_ios_install_denies_unapproved_and_arbitrary_inputs(self):
        s.create_project('fifa16')
        self.assertEqual(s.ios_install_readiness('fifa16'),{'status':'local_setup_required'})
        for project,path in [('Other','HarnessOutputs/FIFA16_Offline_Test130.ipa'),('fifa16','../FIFA16_Offline_Test130.ipa'),('fifa16','HarnessOutputs/Other.ipa'),('fifa16','HarnessOutputs/FIFA16_Offline_Test130.ipa')]:
            with self.assertRaises(ValueError):s.ios_install_start(project,path,'a'*64)

        self.assertIn('device.ios.install.status',{x['name'] for x in s.capability_catalog()['capabilities']})

    def test_apple_profile_preserves_exact_team_app_and_device(self):
        import datetime,time
        now=datetime.datetime.now(datetime.timezone.utc)
        valid={'TeamIdentifier':[s.FIFA_APPLE_TEAM],'Entitlements':{'application-identifier':s.FIFA_APPLE_TEAM+'.'+s.FIFA_DIAGNOSTIC_BUNDLE},'ProvisionedDevices':['a'*40],'ExpirationDate':now+datetime.timedelta(days=6),'DeveloperCertificates':[b'fixture']}
        self.assertGreater(s.ios_apple_validate_profile(valid,'a'*40),time.time())
        for delta in [{'TeamIdentifier':['OTHERTEAM1']},{'Entitlements':{'application-identifier':'wrong'}},{'ProvisionedDevices':['b'*40]},{'ExpirationDate':now-datetime.timedelta(days=1)},{'DeveloperCertificates':[]}]:
            with self.assertRaises(ValueError):s.ios_apple_validate_profile({**valid,**delta},'a'*40)
        cmd=s.ios_apple_export_args({'cider':'/usr/local/bin/cider-fifa'},{'udid':'a'*40},Path('input.ipa'),Path('output.ipa'))
        self.assertNotIn('--install',cmd)
        self.assertIn(s.FIFA_DIAGNOSTIC_BUNDLE,cmd)
        self.assertNotIn('--password',cmd)
        self.assertIn('--output',cmd)
        self.assertIn('device.ios.install.refresh',{x['name'] for x in s.capability_catalog()['capabilities']})

    def test_apple_refresh_requires_success_and_reuses_exact_input(self):
        import time
        s.create_project('fifa16')
        with patch.object(s,'ios_install_policy',return_value=({}, {'cider':'fixture'},None)):
            with self.assertRaises(ValueError):s.ios_install_refresh('fifa16')
            record=s.broker_request({'kind':'ios_install','project':'fifa16','path':'HarnessOutputs/FIFA16_Offline_Test130.ipa','sha256':'a'*64})
            record.update(status='succeeded',provider='apple',profile_expires_at=time.time()+172800,finished_at=time.time());s.broker_save(record)
            self.assertEqual(s.ios_install_refresh('fifa16')['status'],'not_due')
            with patch.object(s,'ios_install_start',return_value={'status':'running'}) as start:
                self.assertEqual(s.ios_install_refresh('fifa16',True)['status'],'running')
                start.assert_called_once_with('fifa16',record['path'],record['sha256'])

    def test_ios_install_status_persists_real_stage(self):
        record=s.broker_request({'kind':'ios_install','project':'fifa16','path':'HarnessOutputs/FIFA16_Offline_Test130.ipa','sha256':'a'*64})
        s.ios_install_progress(record,'installing',37)
        with patch.object(s,'IOS_INSTALL_ACTIVE',True):
            self.assertEqual(s.ios_install_status(record['id'])['percent'],37)
            self.assertEqual(s.deployment_activity()['active_jobs'],1)
        self.assertEqual(s.ios_install_status(record['id'])['status'],'interrupted')

    def test_gradle_cache_refresh_atomic_and_offline(self):
        s.create_project('Demo')
        s.PROJECT_CONFIG['Demo']={'java_runtime':True}
        runtime=Path(self.tmp.name)/'runtime';runtime.mkdir()
        old=runtime/'dependency-cache';(old/'modules-2').mkdir(parents=True)
        (old/'modules-2'/'old.jar').write_bytes(b'old')
        source=Path(self.tmp.name)/'modules-2';source.mkdir()
        (source/'new.jar').write_bytes(b'new')
        (source/'modules-2.lock').write_bytes(b'lock')
        with patch.object(s,'runtime_root',return_value=runtime):
            req=s.gradle_cache_request('Demo')
            self.assertEqual(req['status'],'approval_required')
            got=ops['approve_gradle_cache'](req['id'],str(source))
            self.assertEqual(got['status'],'succeeded')
            self.assertTrue(got['result']['previous_cache_preserved'])
            self.assertEqual((old/'modules-2'/'new.jar').read_bytes(),b'new')
            self.assertFalse((old/'modules-2'/'modules-2.lock').exists())
            backups=list(runtime.glob('.gradle-refresh-*'))
            self.assertEqual(len(backups),1)
            self.assertEqual((backups[0]/'modules-2'/'old.jar').read_bytes(),b'old')
            self.assertEqual(s.gradle_cache_status('Demo')['request_id'],req['id'])

            with self.assertRaises(ValueError):ops['approve_gradle_cache'](req['id'],str(source))
            (source/'bad.jar').symlink_to(source/'new.jar')
            req2=s.gradle_cache_request('Demo')
            with self.assertRaises(OSError):ops['approve_gradle_cache'](req2['id'],str(source))
            self.assertEqual((old/'modules-2'/'new.jar').read_bytes(),b'new')
            self.assertEqual(s.broker_status_request(req2['id'])['status'],'failed')


if __name__=='__main__':unittest.main()


class RuntimeRegression01110(unittest.TestCase):
    def test_agent_observation_retains_patch_identity(self):
        value=str({'path':'app.py','sha256':'a'*64,'text':'x'*9000,'next_offset':2500})
        for limit in (1000, 4000):
            out=s.compact_agent_observation(value,limit)
            self.assertLessEqual(len(out),limit)
            self.assertIn('a'*64,out)
            self.assertIn('app.py',out)
            self.assertIn('next_offset',out)

    def test_browser_probe_uses_shared_discovery(self):
        with patch.object(s,'run_command') as run:
            s.runtime_check_browser('Demo')
            runner=run.call_args.args[1][2]
            compile(runner,'browser-probe','exec')
            self.assertIn('PLAYWRIGHT_BROWSERS_PATH',runner)
            self.assertIn('discover_chromium()',runner)
            self.assertIn("root.parent!=Path('/toolchains')",runner)



    def test_workflow_retry_requires_terminal_failure_and_preserves_plan(self):
        old={'status':'interrupted','project':'Demo','goal':'verify','steps':[{'id':'a','commands':[['python3','-V']],'depends_on':[],'cwd':'.','timeout_seconds':20,'weight':1,'status':'interrupted','job_id':'old'}]}
        with patch.object(s,'workflow_get',return_value=old),patch.object(s,'workflow_create',return_value={'id':'new'}) as create:
            self.assertEqual(s.workflow_retry('old'),{'id':'new'})
            args=create.call_args
            self.assertEqual(args.kwargs['retry_of'],'old')
            self.assertNotIn('job_id',args.args[2][0])
            self.assertNotIn('status',args.args[2][0])
            self.assertEqual(args.args[2][0]['commands'],[['python3','-V']])
            old['status']='running'
            with self.assertRaises(ValueError):s.workflow_retry('old')
            self.assertEqual(create.call_count,1)

    def test_sideloadly_prepare_no_implicit_signing(self):
        import contextlib,hashlib,io,os,plistlib,zipfile
        with tempfile.TemporaryDirectory() as tmp:
            ipa=Path(tmp)/'trial.ipa'
            with zipfile.ZipFile(ipa,'w') as z:
                z.writestr('Payload/fifa.app/Info.plist',plistlib.dumps({'CFBundleExecutable':'fifa'}))
            expected=hashlib.sha256(ipa.read_bytes()).hexdigest()
            def open_ipa(*args):
                return ipa.open('rb')
            with patch.object(s,'broker_host_dir',return_value=contextlib.nullcontext(1)),patch.object(s,'broker_open_read',side_effect=open_ipa),patch.object(s,'ios_status',return_value={'status':'ready'}),patch.object(s,'audit'),patch.object(s,'ios_install_start') as install:
                path='HarnessOutputs/FIFA16_Offline_Test130.ipa'
                out=s.ios_sideloadly_prepare('fifa16',path,expected)
                self.assertEqual(out['status'],'awaiting_external_install')
                self.assertEqual(out['sha256'],expected)
                self.assertFalse(out['installed'])
                self.assertEqual(out['provider'],'sideloadly')
                with self.assertRaises(ValueError):s.ios_sideloadly_prepare('fifa16',path,'0'*64)
                with self.assertRaises(ValueError):s.ios_sideloadly_prepare('fifa16','../other.ipa',expected)
                install.assert_not_called()


    def test_java_browser_adapter_is_bounded_and_compiles(self):
        with patch.object(s,'validate_job_request'),patch.object(s,'_enqueue') as enqueue:
            s.web_e2e('Demo',['python3','-V'],8765,[{'action':'assert_visible','selector':'#out'}])
            runner=enqueue.call_args.args[1][2]
            compile(runner,'browser-e2e','exec')
            self.assertLessEqual(len(runner),8192)
            self.assertIn('discover_java_playwright()',runner)
            self.assertIn('setChromiumSandbox(true)',runner)
            self.assertIn('ServiceWorkerPolicy.BLOCK',runner)
            self.assertNotIn('--no-sandbox',runner)


    def test_resource_policy_is_local_opt_in_and_bounded(self):
        import base64
        jid='a'*32
        argv=['/usr/bin/bwrap','--unshare-all','--','python3','-c','print("$literal")']
        with patch.object(s,'CONFIG',{}):
            self.assertEqual(s.resource_wrap(jid,argv,30,2),(argv,s.ENV,None))
        with patch.object(s,'CONFIG',{'job_resources':{'enabled':True,'memory_mib_per_weight':2048}}):
            with patch.object(s,'resource_status',return_value={'prerequisites_present':False}):
                with self.assertRaises(ValueError):s.resource_wrap(jid,argv,30,2)
            with patch.object(s,'resource_status',return_value={'prerequisites_present':True}):
                cmd,env,unit=s.resource_wrap(jid,argv,30,2)
                self.assertEqual(unit,'wsl-dev-harness-job-'+jid+'.scope')
                self.assertIn('--property=CPUQuota=200%',cmd)
                self.assertIn('--property=MemoryMax=4294967296',cmd)
                self.assertIn('--property=TasksMax=512',cmd)
                self.assertIn('--property=RuntimeMaxSec=45s',cmd)
                self.assertEqual(json.loads(base64.b64decode(cmd[-1]))['argv'],argv)
                compile(cmd[-2],'scope-launcher','exec')
                self.assertNotIn('DBUS_SESSION_BUS_ADDRESS',s.ENV)
        for policy in ({'enabled':1},{'memory_mib_per_weight':0},{'extra':True}):
            with patch.object(s,'CONFIG',{'job_resources':policy}):
                with self.assertRaises(ValueError):s.job_resource_policy()

    def test_resource_stop_only_exact_generated_scope(self):
        with patch.object(s.subprocess,'run') as run:
            with self.assertRaises(ValueError):s.resource_scope_stop('other.service',{})
            run.assert_not_called()
            unit='wsl-dev-harness-job-'+'a'*32+'.scope'
            s.resource_scope_stop(unit,{})
            self.assertEqual(run.call_args.args[0],['/usr/bin/systemctl','--user','stop',unit])

    def test_recovery_reconciles_completed_job_evidence_without_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'workflows';directory.mkdir()
            (directory/('a'*32+'.json')).write_text('{}')
            record={'id':'a'*32,'status':'running','steps':[{'id':'one','status':'submitted','job_id':'job1'},{'id':'two','status':'succeeded'}]}
            with patch.object(s,'STATE',Path(tmp)),patch.object(s,'workflow_get',return_value=record),patch.object(s,'get_job_status',return_value={'status':'succeeded','exit_code':0}),patch.object(s,'workflow_save') as save,patch.object(s,'run_pipeline') as run:
                s.recover_workflows()
                self.assertEqual(record['status'],'succeeded')
                save.assert_called_once()
                run.assert_not_called()

    def test_supervisor_pending_aggregates_bounded_inboxes(self):
        with patch.object(s,'list_projects',return_value=['A','B']),patch.object(s,'supervisor_inbox',side_effect=[{'total':2,'items':[{'agent_id':'a','updated_at':1}]},{'total':1,'items':[{'agent_id':'b','updated_at':2}]}]):
            r=s.supervisor_pending(1)
            self.assertEqual(r['total'],3)
            self.assertEqual(r['items'],[{'project':'B','agent_id':'b','updated_at':2}])
            self.assertFalse(r['automatic_gpt_callback'])


    def test_resource_launcher_checks_kernel_before_exec(self):
        import base64
        unit='wsl-dev-harness-job-'+'a'*32+'.scope'
        args=['/usr/bin/bwrap','--','python3','-c','print("$literal")']
        payload=base64.b64encode(json.dumps({'unit':unit,'cpu_percent':100,'memory_mib':1536,'tasks':256,'argv':args}).encode()).decode()
        values={'/proc/self/cgroup':'0::/user.slice/'+unit,'cpu.max':'100000 100000','memory.max':str(1536*1024*1024),'pids.max':'256'}
        def read(path,*args,**kwargs):
            return values.get(str(path),values.get(path.name,''))
        with patch.object(sys,'argv',['-c',payload]),patch.object(Path,'read_text',read),patch('os.execv') as execute,patch('builtins.print'):
            exec(s.RESOURCE_SCOPE_LAUNCHER,{})
            execute.assert_called_once_with(args[0],args)
            execute.reset_mock()
            for key,bad in [('cpu.max','max 100000'),('memory.max','max'),('pids.max','257')]:
                original=values[key];values[key]=bad
                with self.assertRaises(SystemExit):exec(s.RESOURCE_SCOPE_LAUNCHER,{})
                values[key]=original
            execute.assert_not_called()

    def test_git_drift_compares_actual_blobs_without_checkout_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);workspace=root/'workspace';workspace.mkdir()
            local=workspace/'Demo';local.mkdir()
            cache=root/'repo';cache.mkdir()
            def git(*args):
                return subprocess.check_output(['/usr/bin/git','-C',str(cache),*args],stderr=subprocess.STDOUT,text=True).strip()
            git('init','-b','main');git('config','user.email','test@example.invalid');git('config','user.name','Test')
            (cache/'same.py').write_text('same\n');(cache/'different.py').write_text('remote\n')
            (cache/'remote.py').write_text('remote\n')
            git('add','.');git('commit','-m','base');oid=git('rev-parse','HEAD')
            (local/'same.py').write_text('same\n');(local/'different.py').write_text('local\n');(local/'local.py').write_text('local\n')
            with patch.object(s,'ROOT',workspace),patch.object(s,'PROJECTS',('Demo',)),patch.object(s,'DYNAMIC_PROJECTS',{}),patch.object(s,'STATE',root/'state'),patch.object(s,'git_broker_config',return_value={'repository':'Example/demo'}),patch.object(s,'git_broker_cache',return_value=cache/'.git'):
                report=s.git_remote_drift('Demo','main',oid,['same.py','different.py','local.py','remote.py','missing.py'])
                self.assertEqual(report['counts'],{'identical':1,'different':1,'local_only':1,'remote_only':1,'absent_both':1})
                self.assertFalse(report['checkout_changed'])
                self.assertEqual((local/'different.py').read_text(),'local\n')
                with self.assertRaises(ValueError):s.git_remote_drift('Demo','main','a'*40,['same.py'])
                with self.assertRaises(ValueError):s.git_remote_drift('Demo','main',oid,['../other'])


    def test_external_ios_verification_does_not_attest_binary(self):
        item={'CFBundleIdentifier':s.FIFA_DIAGNOSTIC_BUNDLE,'ApplicationIdentifier':s.FIFA_APPLE_TEAM+'.'+s.FIFA_DIAGNOSTIC_BUNDLE,'CFBundleShortVersionString':'3.2.113645','CFBundleVersion':'42','Sensitive':'not returned'}
        with patch.object(s,'ios_session',return_value=contextlib.nullcontext({'udid':'test-device','process':'fifa'})),patch.object(s,'ios_connection',return_value={'status':'ready'}),patch.object(s,'ios_tool',return_value='/usr/bin/ideviceinstaller'),patch.object(s,'ios_install_installed',return_value=item),patch.object(s,'audit'):
            result=s.ios_sideloadly_installed('fifa16')
            self.assertTrue(result['signing_identity_matches'])
            self.assertFalse(result['exact_binary_verified'])
            self.assertEqual(result['build'],'42')
            self.assertNotIn('Sensitive',result)
            self.assertNotIn('udid',result)
            with self.assertRaises(ValueError):s.ios_sideloadly_installed('Other')


class WirelessRegression01112(unittest.TestCase):
    def test_lan_connection_never_uses_usb(self):
        p={'udid':'a'*40}
        with patch.object(s,'ios_tool',side_effect=lambda x:'/usr/bin/'+x),patch.object(s,'ios_capture',side_effect=[(b'a'*40+b'\n','exit',0),(b'','exit',0)]) as cap:
            self.assertEqual(s.ios_connection(p,'lan')['status'],'ready')
            self.assertEqual(cap.call_args_list[0].args[0],['/usr/bin/idevice_id','-n'])
            self.assertEqual(cap.call_args_list[1].args[0],['/usr/bin/idevicepair','-n','-u','a'*40,'validate'])
        with patch.object(s,'ios_tool',return_value='/usr/bin/idevice_id'),patch.object(s,'ios_capture',return_value=(b'', 'exit',0)) as cap:
            self.assertEqual(s.ios_connection(p,'lan')['status'],'device_not_visible')
            self.assertEqual(cap.call_count,1)

    def test_lan_documents_uses_network_only_worker(self):
        p={'udid':'a'*40,'process':'fifa','diagnostic_bundle':s.FIFA_DIAGNOSTIC_BUNDLE}
        raw=json.dumps({'status':'captured','text':'test','bytes':4}).encode()
        with patch.object(s,'ios_session',return_value=contextlib.nullcontext(p)),patch.object(s,'ios_connection',return_value={'status':'ready'}) as connection,patch.object(s,'ios_capture',return_value=(raw,'exit',0)) as cap,patch.object(s,'audit'):
            out=s.ios_documents('fifa16','FIFA16_LocalUT.log',0,4,transport='lan')
            self.assertEqual(out['transport'],'lan')
            self.assertEqual(out['text'],'test')
            connection.assert_called_once_with(p,'lan')
            worker=cap.call_args.args[0][3]
            compile(worker,'<network-worker>','exec')
            self.assertIn('idevice_new_with_options',worker)
            self.assertIn('udid.encode(),2)',worker)
            self.assertNotIn('fn(lib,"idevice_new",',worker)
            with self.assertRaises(ValueError):s.ios_documents('fifa16','save.db',0,4,'lan')

    def test_lan_syslog_preserves_filter_and_network_only(self):
        p={'udid':'a'*40,'process':'fifa'}
        raw=b'Nov 29 02:00:00 fifa[12] hello\nNov 29 02:00:00 other[13] no\n'
        with patch.object(s,'ios_session',return_value=contextlib.nullcontext(p)),patch.object(s,'ios_connection',return_value={'status':'ready'}),patch.object(s,'ios_tool',return_value='/usr/bin/idevicesyslog'),patch.object(s,'ios_capture',return_value=(raw,'duration',-9)) as cap,patch.object(s,'audit'):
            out=s.ios_syslog('fifa16',transport='lan')
            self.assertEqual(out['transport'],'lan')
            self.assertEqual(out['lines'],1)
            self.assertNotIn('other',out['log'])
            self.assertIn('-n',cap.call_args.args[0])
            with self.assertRaises(ValueError):s.ios_syslog('Demo',transport='lan')

    def test_sideloadly_wifi_prepare_independent_of_usb(self):
        import hashlib,plistlib,zipfile
        with tempfile.TemporaryDirectory() as tmp:
            ipa=Path(tmp)/'trial.ipa'
            with zipfile.ZipFile(ipa,'w') as z:z.writestr('Payload/fifa.app/Info.plist',plistlib.dumps({'CFBundleExecutable':'fifa'}))
            expected=hashlib.sha256(ipa.read_bytes()).hexdigest()
            with patch.object(s,'broker_host_dir',return_value=contextlib.nullcontext(1)),patch.object(s,'broker_open_read',side_effect=lambda *a:ipa.open('rb')),patch.object(s,'ios_status') as usb,patch.object(s,'ios_install_start') as install,patch.object(s,'audit'):
                out=s.ios_sideloadly_prepare('fifa16','HarnessOutputs/FIFA16_Offline_Test134.ipa',expected,'wifi')
                self.assertEqual(out['transport'],'wifi')
                self.assertFalse(out['installed'])
                self.assertFalse(out['windows_wifi_verified'])
                self.assertFalse(out['usb_required'])
                usb.assert_not_called()
                install.assert_not_called()
