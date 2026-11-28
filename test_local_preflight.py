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
