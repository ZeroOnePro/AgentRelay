import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server

ops=runpy.run_path(str(Path(__file__).with_name('deployment-supervisor.py')))


class SupervisorTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.state=self.root/'state'
        self.source=self.root/'source';self.source.mkdir()
        (self.source/'dashboard_static').mkdir()
        for name in ops['FILES']:(self.source/name).write_text('fixture '+name)
        self.manifest=ops['manifest_for'](ops['release_bytes'](self.source))
        self.rid=self.manifest['id']
        self.now=1000
        self.calls=[]
        self.addCleanup(patch.stopall)
        patch.object(server,'STATE',self.state).start()

    def approve(self):
        return ops['approve_release'](self.state,self.source,self.rid)

    def queue(self,bootstrap=False):
        self.approve()
        item=ops['enqueue_local'](self.state,self.rid,bootstrap)
        self.now=item['created_at']+1
        return item

    def tick(self,active=0,supported=True,code=0,ready=True,runner=None):
        def deploy(path,log):
            self.calls.append((path,log))
            self.assertEqual(ops['verify_release'](self.state,self.rid)[0],path)
            self.assertTrue((self.state/'deployment-drain.json').is_file())
            log.write_text('Deployment complete' if code==0 else 'ROLLBACK_OK: prior service restored')
            return code
        return ops['process'](self.state,info=lambda:({'deployment_drain':supported},{'active_jobs':active}),
                              ready=lambda:ready,runner=runner or deploy,now=lambda:self.now)

    def test_release_rejects_symlink_dashboard_directory(self):
        assets=self.source/'dashboard_static'
        sibling=self.source/'outside-assets'
        assets.rename(sibling)
        assets.symlink_to(sibling,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'Unsafe dashboard asset directory'):
            ops['release_bytes'](self.source)

    def test_only_exact_approved_bytes(self):
        with self.assertRaises(ValueError):server.request_deployment(self.rid)
        with self.assertRaises(ValueError):ops['approve_release'](self.state,self.source,'a'*64)
        self.approve()
        path=ops['release_path'](self.state,self.rid)
        (self.source/'server.py').write_text('changed source')
        self.assertEqual(ops['verify_release'](self.state,self.rid)[1],self.manifest)
        self.assertEqual((path/'server.py').read_text(),'fixture server.py')
        (path/'server.py').chmod(0o600)
        (path/'server.py').write_text('changed approved file')
        with self.assertRaises(ValueError):ops['verify_release'](self.state,self.rid)

    def test_remote_request_waits_and_drains_then_deploys_once(self):
        self.approve()
        item=server.request_deployment(self.rid)
        self.now=item['created_at']+1
        self.assertEqual(server.request_deployment(self.rid),item)
        self.assertEqual(self.tick(active=2)['status'],'waiting_for_idle')
        self.assertFalse(self.calls)
        with self.assertRaisesRegex(ValueError,'draining'):
            with server.deployment_admission():self.fail('gate opened')
        self.assertEqual(self.tick()['status'],'succeeded')
        self.assertEqual(len(self.calls),1)
        self.assertFalse((self.state/'deployment-drain.json').exists())
        with server.deployment_admission():pass
        self.assertIsNone(self.tick())
        self.assertEqual(len(self.calls),1)
        status=server.get_deployment_status(self.rid)
        self.assertEqual(status['request']['status'],'succeeded')
        self.assertIn('Deployment complete',status['log_tail'])

    def test_legacy_requires_local_bootstrap(self):
        self.queue()
        item=self.tick(supported=False)
        self.assertEqual(item['status'],'failed')
        self.assertIn('bootstrap',item['reason'])
        self.assertFalse(self.calls)
        self.assertFalse((self.state/'deployment-drain.json').exists())

    def test_explicit_local_bootstrap(self):
        self.queue(bootstrap=True)
        self.assertEqual(self.tick(supported=False)['status'],'succeeded')

    def test_failed_deploy_healthy_rollback_releases_gate(self):
        self.queue()
        result=self.tick(code=1)
        self.assertEqual(result['status'],'failed')
        self.assertFalse((self.state/'deployment-drain.json').exists())
        self.assertIn('ROLLBACK_OK',server.get_deployment_status(self.rid)['log_tail'])

    def test_interrupted_deploy_never_replayed(self):
        self.queue()
        def interrupted(path,log):raise RuntimeError('simulated crash')
        result=self.tick(runner=interrupted)
        self.assertEqual(result['status'],'interrupted')
        self.assertTrue((self.state/'deployment-drain.json').exists())
        self.assertIsNone(self.tick())
        self.assertFalse(self.calls)

    def test_recovered_running_request_not_replayed(self):
        item=self.queue()
        item['status']='running'
        ops['atomic_json'](self.state/'deploy-queue'/(self.rid+'.json'),item)
        ops['atomic_json'](self.state/'deployment-drain.json',{'id':self.rid})
        result=self.tick()
        self.assertEqual(result['status'],'interrupted')
        self.assertTrue((self.state/'deployment-drain.json').exists())
        self.assertFalse(self.calls)

    def test_corrupted_approved_release_not_executed(self):
        self.queue()
        path=ops['release_path'](self.state,self.rid)
        (path/'deploy.sh').chmod(0o600)
        (path/'deploy.sh').write_text('changed')
        result=self.tick()
        self.assertEqual(result['status'],'failed')
        self.assertFalse(self.calls)

    def test_drain_expiration(self):
        self.queue()
        self.tick(active=1)
        self.now+=3601
        result=self.tick(active=1)
        self.assertEqual(result['status'],'failed')
        self.assertIn('expired',result['reason'])
        self.assertFalse((self.state/'deployment-drain.json').exists())

    def test_run_deploy_copies_exact_release_to_disposable_stage(self):
        self.approve()
        approved=ops['release_path'](self.state,self.rid)
        def fake_run(argv,**kwargs):
            stage=Path(kwargs['cwd'])
            self.assertNotEqual(stage,approved)
            self.assertEqual(ops['manifest_for'](ops['release_bytes'](stage)),self.manifest)
            if argv[0]=='/bin/bash':
                self.assertEqual(argv,['/bin/bash',str(stage/'deploy.sh')])
                (stage/'__pycache__').mkdir(exist_ok=True)
            else:
                self.assertEqual(argv[-1],str(stage/'smoke-universal.py'))
            return type('Result',(),{'returncode':0})()
        with patch('subprocess.run',side_effect=fake_run):
            self.assertEqual(ops['run_deploy'](approved,self.root/'deploy.log'),0)
        self.assertEqual(ops['verify_release'](self.state,self.rid)[1],self.manifest)



    def test_catalog_change_is_detected_not_claimed_refreshed(self):
        self.queue()
        states=iter([({'deployment_drain':True,'tool_catalog_sha256':'a'*64,'version':'old'},{'active_jobs':0}),
                     ({'deployment_drain':True,'tool_catalog_sha256':'b'*64,'version':'new','tool_count':42},{'active_jobs':0})])
        def deploy(path,log):log.write_text('Deployment complete');return 0
        result=ops['process'](self.state,info=lambda:next(states),ready=lambda:True,
                              runner=deploy,now=lambda:self.now)
        self.assertEqual(result['status'],'succeeded')
        self.assertTrue(result['client_schema_refresh_required'])
        self.assertEqual(result['tool_count'],42)

    def test_uncertain_rollback_keeps_admission_paused(self):
        self.queue()
        def deploy(path,log):log.write_text('ROLLBACK_FAILED: unknown state');return 1
        result=self.tick(runner=deploy)
        self.assertEqual(result['status'],'failed')
        self.assertTrue((self.state/'deployment-drain.json').exists())

    def test_integration_preflight_failure_never_runs_deploy(self):
        self.approve()
        approved=ops['release_path'](self.state,self.rid)
        with patch('subprocess.run',return_value=type('Result',(),{'returncode':1})()) as run:
            self.assertEqual(ops['run_deploy'](approved,self.root/'failed.log'),1)
            self.assertEqual(run.call_count,1)
            self.assertIn('PREFLIGHT_FAILED:',(self.root/'failed.log').read_text())


    def enable_fixture_policy(self):
        # The policy pins the actual executing supervisor, not a mutable fixture.
        (self.source/'deployment-supervisor.py').write_bytes(Path(ops['auto_policy'].__globals__['__file__']).read_bytes())
        data=ops['release_bytes'](self.source)
        manifest=ops['manifest_for'](data)
        policy={'enabled':True,'repository':ops['AUTO_REPO'],'ref':ops['AUTO_REF'],
                'anchor_commit':'a'*40,'anchor_release':manifest['id'],
                'pinned_files':{name:manifest['files'][name] for name in ops['AUTO_PINNED']}}
        ops['atomic_json'](self.state/'auto-main-policy.json',policy)
        return data,policy

    def test_auto_main_opt_in_exact_bytes_dedup_and_pin_changes(self):
        self.assertIsNone(ops['auto_discover'](self.state,now=lambda:1000))
        data,policy=self.enable_fixture_policy()
        seen=[]
        def fetch(state,ancestor):
            seen.append(ancestor);return 'b'*40,data
        result=ops['auto_discover'](self.state,now=lambda:1000,fetch=fetch)
        rid=ops['manifest_for'](data)['id']
        self.assertEqual(result['status'],'queued')
        self.assertEqual(result['release_id'],rid)
        self.assertEqual(seen,['a'*40])
        self.assertEqual(ops['verify_release'](self.state,rid)[1],ops['manifest_for'](data))
        self.assertIsNone(ops['auto_discover'](self.state,now=lambda:1030,fetch=fetch))
        self.assertEqual(len(seen),1)
        again=ops['auto_discover'](self.state,now=lambda:1061,fetch=fetch)
        self.assertEqual(again['release_id'],rid)
        self.assertEqual(seen[-1],'b'*40)
        self.assertEqual(len(list((self.state/'deploy-queue').glob('*.json'))),1)
        changed={**data,'deploy.sh':b'changed installer'}
        blocked=ops['auto_discover'](self.state,now=lambda:1122,fetch=lambda *_:('c'*40,changed))
        self.assertEqual(blocked['status'],'blocked')
        self.assertIn('Pinned',blocked['reason'])
        self.assertEqual(len(list((self.state/'deploy-queue').glob('*.json'))),1)

    def test_auto_main_failed_release_not_replayed_and_next_descendant_allowed(self):
        data,policy=self.enable_fixture_policy()
        first=ops['auto_discover'](self.state,now=lambda:1000,fetch=lambda *_:('b'*40,data))
        rid=first['release_id'];path=self.state/'deploy-queue'/(rid+'.json')
        r=ops['record'](path);r['status']='failed';ops['atomic_json'](path,r)
        failed=ops['auto_discover'](self.state,now=lambda:1061,fetch=lambda *_:('b'*40,data))
        self.assertEqual(failed['status'],'failed')
        self.assertEqual(ops['record'](path)['status'],'failed')
        new={**data,'server.py':b'new runtime code'}
        def fetch(_,ancestor):
            self.assertEqual(ancestor,'b'*40)
            return 'c'*40,new
        second=ops['auto_discover'](self.state,now=lambda:1122,fetch=fetch)
        self.assertEqual(second['status'],'queued')
        self.assertNotEqual(second['release_id'],rid)
        self.assertEqual(len(list((self.state/'deploy-queue').glob('*.json'))),2)

    def test_auto_main_preserves_active_agent_workflow_and_model(self):
        data,_=self.enable_fixture_policy()
        result=ops['auto_discover'](self.state,now=lambda:1000,fetch=lambda *_:('b'*40,data))
        rid=result['release_id'];q=ops['record'](self.state/'deploy-queue'/(rid+'.json'))
        for key in ('active_agents','active_workflows','model_maintenance'):
            activity={'active_jobs':0,'active_agents':0,'active_workflows':0,'model_maintenance':False,key:1}
            out=ops['process'](self.state,info=lambda:({'deployment_drain':True},activity),ready=lambda:True,runner=lambda *_:self.fail('active work interrupted'),now=lambda:q['created_at']+1)
            self.assertEqual(out['status'],'waiting_for_idle')
            self.assertFalse((self.state/'deployment-drain.json').exists())
        def deploy(path,log):
            self.assertTrue((self.state/'deployment-drain.json').exists())
            log.write_text('Deployment complete')
            return 0
        out=ops['process'](self.state,info=lambda:({'deployment_drain':True},{'active_jobs':0,'active_agents':0,'active_workflows':0,'model_maintenance':False}),ready=lambda:True,runner=deploy,now=lambda:q['created_at']+2)
        self.assertEqual(out['status'],'succeeded')

    def test_auto_main_real_git_regular_blob_contract(self):
        import subprocess
        env={'PATH':'/usr/bin:/bin','HOME':str(self.root),'LANG':'C.UTF-8',
             'GIT_AUTHOR_NAME':'Fixture','GIT_AUTHOR_EMAIL':'fixture@localhost',
             'GIT_COMMITTER_NAME':'Fixture','GIT_COMMITTER_EMAIL':'fixture@localhost',
             'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null'}
        def git(*args):
            return subprocess.check_output(['/usr/bin/git','-C',str(self.source),*args],env=env,stderr=subprocess.DEVNULL).decode().strip()
        git('init','-q');git('add','--',*ops['FILES']);git('commit','-qm','fixture')
        head=git('rev-parse','HEAD')
        self.assertEqual(ops['auto_read_release'](self.source/'.git',head),ops['release_bytes'](self.source))
        (self.source/'server.py').unlink();(self.source/'server.py').symlink_to('probe.py')
        git('add','--','server.py');git('commit','-qm','symlink')
        with self.assertRaisesRegex(ValueError,'Non-regular'):ops['auto_read_release'](self.source/'.git',git('rev-parse','HEAD'))

    def test_auto_main_rejects_changed_supervisor_and_disabled_policy(self):
        data,policy=self.enable_fixture_policy()
        policy['pinned_files']['deployment-supervisor.py']='f'*64
        ops['atomic_json'](self.state/'auto-main-policy.json',policy)
        with self.assertRaisesRegex(ValueError,'Installed supervisor differs'):ops['auto_policy'](self.state)
        ops['disable_auto_main'](self.state)
        self.assertIsNone(ops['auto_policy'](self.state))
        self.assertFalse(server.deployment_auto_status()['enabled'])


if __name__=='__main__':unittest.main()
