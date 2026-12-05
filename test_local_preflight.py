import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
import server

ops=runpy.run_path(str(Path(__file__).with_name('local-preflight.py')))


class PreflightTest(unittest.TestCase):
    def test_broker_confirmation_separate_nonseekable_terminal_streams(self):
        import io
        for answer,expected in [('APPROVE\n',True),('DECLINE\n',False),('',False)]:
            class Terminal(io.StringIO):
                def seekable(self):return False
                def close(self):self.saved=self.getvalue();super().close()
            reader,writer=Terminal(answer),Terminal()
            with patch('builtins.open',side_effect=[reader,writer]) as opener:
                self.assertEqual(expected,ops['confirm_broker_tty']())
            self.assertEqual([('r',),('w',)], [call.args[1:] for call in opener.call_args_list])
            self.assertTrue(all(call.args[0]=='/dev/tty' for call in opener.call_args_list))
            self.assertIn('Type APPROVE:',writer.saved)

    def test_broker_confirmation_no_terminal_fails_closed(self):
        with patch('builtins.open',side_effect=OSError('No controlling terminal')):
            with self.assertRaises(OSError):ops['confirm_broker_tty']()

    def test_npm_direct_bundle_requires_pinned_registry_owner(self):
        import copy
        root='node_modules/@tailwindcss/oxide-wasm32-wasi'
        child=root+'/node_modules/@emnapi/core'
        owner={'version':'4.3.5','resolved':'https://registry.npmjs.org/@tailwindcss/oxide-wasm32-wasi/-/oxide-wasm32-wasi-4.3.5.tgz',
               'integrity':'sha512-'+'A'*86+'==','bundleDependencies':['@emnapi/core'],
               'dependencies':{'@emnapi/core':'^1.11.3'}}
        lock={'lockfileVersion':3,'packages':{'':{},root:owner,child:{'version':'1.11.3','inBundle':True}}}
        validate=ops['validate_npm_lock']
        self.assertEqual(validate({},lock),2)
        mutations=[
            lambda x: x['packages'][root].pop('integrity'),
            lambda x: x['packages'][root].update(resolved='https://example.invalid/pkg.tgz'),
            lambda x: x['packages'][root].update(bundleDependencies=[]),
            lambda x: x['packages'][root].update(dependencies={}),
            lambda x: x['packages'][root].update(inBundle=True),
            lambda x: x['packages'][child].update(resolved='https://example.invalid/pkg.tgz'),
            lambda x: x['packages'][child].update(version='file:../private'),
            lambda x: x['packages'][child].update(link=True),
            lambda x: x['packages'].pop(root),
            lambda x: x.update(lockfileVersion=2),
        ]
        for change in mutations:
            broken=copy.deepcopy(lock)
            change(broken)
            with self.assertRaises(ValueError):
                validate({},broken)

    def test_npm_preparation_isolates_user_and_global_config(self):
        import subprocess
        import shutil
        import zipfile
        if not shutil.which('npm'):
            self.skipTest('npm unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            package=root/'package.json';lock=root/'package-lock.json';bundle=root/'bundle.zip'
            package.write_text(json.dumps({'name':'synthetic','version':'1.0.0','private':True}))
            lock.write_text(json.dumps({'name':'synthetic','version':'1.0.0','lockfileVersion':3,'packages':{'':{'name':'synthetic','version':'1.0.0'}}}))
            real_run=subprocess.run
            def offline_fetch(cmd,**kwargs):
                env=kwargs['env']
                user=Path(env['NPM_CONFIG_USERCONFIG']);glob=Path(env['NPM_CONFIG_GLOBALCONFIG'])
                self.assertNotEqual(user,glob)
                self.assertEqual(user.read_bytes(),b'')
                self.assertEqual(glob.read_bytes(),b'')
                self.assertIn('--userconfig='+str(user),cmd)
                self.assertIn('--globalconfig='+str(glob),cmd)
                self.assertIn('--ignore-scripts',cmd)
                return real_run([*cmd,'--offline'],**kwargs)
            with patch('subprocess.run',side_effect=offline_fetch):
                ops['prepare_npm_bundle'](str(package),str(lock),str(bundle),hashlib.sha256(lock.read_bytes()).hexdigest())
            with zipfile.ZipFile(bundle) as archive:
                self.assertEqual(archive.read('package-lock.json'),lock.read_bytes())
                self.assertNotIn('user.npmrc',archive.namelist())
                self.assertNotIn('global.npmrc',archive.namelist())

    def test_npm_runtime_profile_uses_registered_bin_only(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);directory=root/'node24'/'bin';directory.mkdir(parents=True)
            for name in ('node','npm'):
                path=directory/name;path.write_text('#!/bin/sh\nexit 0\n');path.chmod(0o700)
            spec={'bins':['bin'],'executables':['node','npm']}
            with patch.object(server,'recover_projects'),patch.object(server,'runtime_profiles',return_value={'node24':spec}),patch.object(server,'runtime_profile_args'),patch.object(server,'runtime_root',return_value=root):
                self.assertEqual(directory,ops['npm_runtime_bin']('Demo','node24'))
                with self.assertRaises(ValueError):ops['npm_runtime_bin']('Demo','missing')
                (directory/'npm').unlink()
                (directory/'npm').symlink_to('/usr/bin/npm')
                with self.assertRaises(ValueError):ops['npm_runtime_bin']('Demo','node24')

    def test_refresh_npm_preserves_ready_request_and_requires_exact_manifests(self):
        from threading import RLock
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);base=root/'dependency-requests';base.mkdir()
            previous={'id':'a'*32,'project':'Demo','manager':'npm','directory':'frontend',
                      'manifest_hashes':{'frontend/package.json':'b'*64,'frontend/package-lock.json':'c'*64},'status':'ready'}
            g=ops['refresh_npm_dependency_request'].__globals__
            def read(project,relative):return {'sha256':previous['manifest_hashes'][relative]}
            with patch.object(server,'recover_projects'),patch.object(server,'get_dependency_bundle_status',return_value=previous),patch.object(server,'read_file',side_effect=read),patch.object(server,'STATE',root),patch.object(server,'LOCK',RLock()),patch.object(server,'audit'),patch.dict(g,{'npm_runtime_bin':lambda *a:root,'approve_dependency_request':lambda rid,profile:(rid,profile)}):
                rid,profile=ops['refresh_npm_dependency_request'](previous['id'],'node24')
                self.assertNotEqual(rid,previous['id']);self.assertEqual(profile,'node24')
                record=server.get_dependency_bundle_status.return_value
                self.assertEqual(record['status'],'ready')
                saved=json.loads((base/rid/'request.json').read_text())
                self.assertEqual(saved['manifest_hashes'],previous['manifest_hashes'])
                self.assertEqual(saved['status'],'awaiting_approval')
                with patch.object(server,'read_file',return_value={'sha256':'d'*64}):
                    with self.assertRaises(ValueError):ops['refresh_npm_dependency_request'](previous['id'],'node24')

    def test_pin_parser(self):
        h='a'*64
        self.assertEqual(ops['locked_requirements']('# note\nfoo==1.2 --hash=sha256:'+h),'foo==1.2 --hash=sha256:'+h+'\n')
        for bad in ['foo>=1','foo==1','-r other','--extra-index-url https://example.com','foo @ https://example.com/x.whl','foo==1 --hash=sha256:'+h+' --index-url https://example.com']:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                ops['locked_requirements'](bad)

    def test_register_input_preserves_config_and_pins_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);conf=root/'config.json';ipa=root/'input.ipa'
            ipa.write_bytes(b'synthetic')
            conf.write_text(json.dumps({'workspace':str(root),'projects':{'demo':{'java_runtime':True}},'worker_limit':7}))
            h=hashlib.sha256(b'synthetic').hexdigest()
            ops['register_input'](conf,'demo','base.ipa',str(ipa),h)
            c=json.loads(conf.read_text())
            self.assertTrue(c['projects']['demo']['java_runtime'])
            self.assertEqual(c['projects']['demo']['inputs']['base.ipa'],str(ipa))
            self.assertEqual(c['projects']['demo']['input_hashes']['base.ipa'],h)
            self.assertEqual(c['worker_limit'],7)
            with self.assertRaises(ValueError):ops['register_input'](conf,'demo','base.ipa',str(ipa),'0'*64)

    def test_reviewed_java_source_exact_bytes_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);conf=root/'config.json';project=root/'demo'
            rel='src/main/java/com/example/EasyCredentials.java'
            path=project/rel;path.parent.mkdir(parents=True)
            data=b'class EasyCredentials {}'
            path.write_bytes(data);(path.parent/'secrets.txt').write_text('not permitted')
            conf.write_text(json.dumps({'workspace':str(root),'projects':{'demo':{}}}))
            h=server.digest(data)
            self.assertFalse(server.allowed(path.name))
            ops['approve_java_source'](conf,'demo',rel,h)
            c=json.loads(conf.read_text());reviewed=c['projects']['demo']['reviewed_java_sources']
            server.snapshot(project,root/'default')
            self.assertFalse((root/'default'/rel).exists())
            server.snapshot(project,root/'approved',reviewed_sources=reviewed)
            self.assertEqual((root/'approved'/rel).read_bytes(),data)
            self.assertFalse((root/'approved'/rel).with_name('secrets.txt').exists())
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'changed'):
                server.snapshot(project,root/'changed',reviewed_sources=reviewed)
            for bad in ['.ssh/EasyCredentials.java','src/main/java/../EasyCredentials.java','src/main/java/com/example/secrets.txt','src/main/java/com/example/key.pem']:
                with self.subTest(bad=bad): self.assertFalse(server.reviewed_java_path(bad))

    def test_boot_check_rejects_same_boot(self):
        with tempfile.TemporaryDirectory() as tmp:
            record=Path(tmp)/'boot.json'
            first='a'*8+'-'+'a'*4+'-'+'a'*4+'-'+'a'*4+'-'+'a'*12
            second=first.replace('a','b')
            self.assertEqual(ops['boot_check'](record,'record',first,lambda:0),0)
            self.assertEqual(ops['boot_check'](record,'verify',first,lambda:0),1)
            self.assertEqual(ops['boot_check'](record,'verify',second,lambda:1),1)
            self.assertEqual(ops['boot_check'](record,'verify',second,lambda:0),0)



    def test_wheelhouse_bundle_is_pinned_and_never_overwrites(self):
        import zipfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);lock=root/'requirements.lock';output=root/'offline.zip'
            lock.write_text('demo==1 --hash=sha256:'+'a'*64+'\n')
            def fetch(cmd,**kwargs):
                self.assertIn('--require-hashes',cmd)
                self.assertIn('--only-binary=:all:',cmd)
                self.assertIn('--isolated',cmd)
                self.assertNotIn('PIP_INDEX_URL',kwargs['env'])
                Path(cmd[cmd.index('--dest')+1],'demo-1-py3-none-any.whl').write_bytes(b'wheel fixture')
            with patch('subprocess.run',side_effect=fetch) as call:
                ops['prepare_wheelhouse'](str(lock),str(output))
                with zipfile.ZipFile(output) as z:
                    self.assertEqual(set(z.namelist()),{'requirements.lock','wheels/demo-1-py3-none-any.whl'})
                    self.assertEqual(z.read('requirements.lock'),lock.read_bytes())
                with self.assertRaises(ValueError):ops['prepare_wheelhouse'](str(lock),str(output))
                self.assertEqual(call.call_count,1)

if __name__=='__main__':unittest.main()
