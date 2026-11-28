import asyncio
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import server

ops=runpy.run_path(str(Path(__file__).with_name('verify-local-ops.py')))


class LocalOpsTest(unittest.TestCase):
    def test_git_smoke_removes_only_own_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace=Path(tmp)
            root=workspace/'demo';root.mkdir()
            def git(*args):
                return subprocess.check_output(['/usr/bin/git','-C',str(root),*args],stderr=subprocess.STDOUT,text=True).strip()
            git('init','-b','main')
            git('config','user.name','Test')
            git('config','user.email','test@example.invalid')
            (root/'base.txt').write_text('base')
            git('add','base.txt');git('commit','-m','base')
            git('branch','harness/keep')
            (root/'base.txt').write_text('staged user change');git('add','base.txt')
            index=(root/'.git/index').read_bytes()
            head=git('rev-parse','HEAD')
            async def call(name,args):
                self.assertEqual(name,'git_commit_branch')
                return server.git_commit_branch(**args)
            with patch.object(server,'ROOT',workspace),patch.object(server,'STATE',workspace/'state'),patch.object(server,'PROJECTS',('demo',)):
                with tempfile.TemporaryDirectory(prefix='harness-smoke-',dir=root) as folder:
                    asyncio.run(ops['check_git'](call,'demo',root,Path(folder)))
            self.assertEqual(git('rev-parse','HEAD'),head)
            self.assertEqual((root/'.git/index').read_bytes(),index)
            self.assertEqual(git('for-each-ref','--format=%(refname)','refs/heads/harness'),'refs/heads/harness/keep')
            self.assertEqual((root/'base.txt').read_text(),'staged user change')

if __name__=='__main__':unittest.main()
