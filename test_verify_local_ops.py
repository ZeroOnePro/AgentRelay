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


    def test_docker_approval_real_controlling_tty(self):
        import errno
        import os
        import pty
        import select
        import signal
        import sys
        import time
        helper=str(Path(__file__).with_name('local-docker-build.py').resolve())
        code="import runpy,sys; approve=runpy.run_path(sys.argv[1])['approve']; sys.exit(0 if approve({'id':'0123456789abcdef'}) else 3)"
        for answer,expected in [('BUILD 0123456789ab',0),('NO',3)]:
            with self.subTest(answer=answer):
                pid,fd=pty.fork()
                if pid==0:
                    os.execv(sys.executable,[sys.executable,'-u','-c',code,helper])
                output=b''
                reaped=False
                sent=False
                try:
                    deadline=time.monotonic()+8
                    while time.monotonic()<deadline:
                        ready,_,_=select.select([fd],[],[],.1)
                        if ready:
                            try: chunk=os.read(fd,4096)
                            except OSError as exc:
                                if exc.errno==errno.EIO:break
                                raise
                            if not chunk:break
                            output+=chunk
                            if not sent and b'type BUILD 0123456789ab: ' in output:
                                os.write(fd,(answer+'\n').encode())
                                sent=True
                        ended,status=os.waitpid(pid,os.WNOHANG)
                        if ended:
                            reaped=True
                            break
                    if not reaped:
                        while time.monotonic()<deadline:
                            ended,status=os.waitpid(pid,os.WNOHANG)
                            if ended:
                                reaped=True
                                break
                            time.sleep(.02)
                    self.assertTrue(reaped,output.decode(errors='replace'))
                    self.assertTrue(sent,output.decode(errors='replace'))
                    self.assertEqual(os.waitstatus_to_exitcode(status),expected,output.decode(errors='replace'))
                    self.assertNotIn(b'UnsupportedOperation',output)
                finally:
                    os.close(fd)
                    if not reaped:
                        try:os.kill(pid,signal.SIGKILL)
                        except ProcessLookupError:pass
                        os.waitpid(pid,0)

    def test_docker_approval_without_tty_fails_closed(self):
        import sys
        helper=str(Path(__file__).with_name('local-docker-build.py').resolve())
        code="import runpy,sys; approve=runpy.run_path(sys.argv[1])['approve']; sys.exit(0 if approve({'id':'0123456789abcdef'}) else 3)"
        result=subprocess.run([sys.executable,'-c',code,helper],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True,timeout=8)
        self.assertEqual(result.returncode,3,result.stderr.decode())
        self.assertIn(b'Interactive approval unavailable',result.stderr)


    def test_explicit_smoke_approval_exact_context_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage=Path(tmp)
            (stage/'Dockerfile').write_bytes(ops['SMOKE_DOCKERFILE'])
            (stage/'docker-smoke.txt').write_bytes(ops['SMOKE_PAYLOAD'])
            fingerprint,count=server.fingerprint_context(stage)
            summary={'run_network':False,'run_network_mode':'none',
                     'dockerfile_sha256':server.digest(ops['SMOKE_DOCKERFILE']),
                     'staged_context':str(stage),'context_sha256':fingerprint,'file_count':count}
            self.assertTrue(ops['approve_exact_smoke'](summary))
            for changes in [{'run_network':True},{'run_network_mode':'default'},{'dockerfile_sha256':'bad'},{'context_sha256':'bad'},{'file_count':3}]:
                with self.subTest(changes=changes),self.assertRaises(ValueError):
                    ops['approve_exact_smoke']({**summary,**changes})
            (stage/'extra').write_text('unexpected')
            with self.assertRaises(ValueError):
                ops['approve_exact_smoke'](summary)
            (stage/'extra').unlink()
            (stage/'docker-smoke.txt').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                ops['approve_exact_smoke'](summary)

if __name__=='__main__':unittest.main()
