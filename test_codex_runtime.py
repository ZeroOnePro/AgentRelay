import hashlib
from pathlib import Path
import tempfile
import time
import unittest
import codex_runtime as c

class CodexRuntimeTests(unittest.TestCase):
    def test_local_only_flags(self):
        a=c.codex_args("qwen3.6:35b-a3b-coding-mtp-q4_K_M")
        self.assertIn("--oss",a); self.assertIn("ollama",a)
        self.assertIn("workspace-write",a); self.assertEqual(a[-1],"-")
        for m in ("gpt-5","qwen-cloud","qwen-remote","qwen;sh"):
            with self.assertRaises(ValueError): c.codex_args(m)
    def test_exact_resume(self):
        sid="01234567-1234-1234-1234-123456789abc"
        a=c.codex_args("qwen3.6",sid,True)
        self.assertEqual(a[-3:],["resume",sid,"-"])
        self.assertIn("read-only",a)
        with self.assertRaises(ValueError): c.codex_args("qwen3.6","--last")
    def fixture(self,root,script):
        p=root/"launcher";p.write_text("#!/usr/bin/python3\n"+script);p.chmod(0o700)
        work=root/"work";work.mkdir()
        state=root/"state";state.mkdir()
        return {"enabled":True,"launcher":str(p),"launcher_sha256":hashlib.sha256(p.read_bytes()).hexdigest()},work,state
    def test_success_and_prompt_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),'''
import json,sys,os
assert "OPENAI_API_KEY" not in os.environ
assert "--oss" in sys.argv and "ollama" in sys.argv
assert sys.stdin.read()=="test"
print(json.dumps({"type":"thread.started","thread_id":"01234567-1234-1234-1234-123456789abc"}))
print(json.dumps({"type":"turn.completed"}))
''')
            r=c.run(cfg,"qwen3.6",w,s,"test",time.time()+10,lambda:False)
            self.assertEqual(r["status"],"succeeded")
            self.assertEqual(r["events"],2)
            self.assertFalse(list(s.glob("prompt-*")))
    def test_exit_zero_without_completion_is_failure(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"print('not an event')")
            self.assertEqual(c.run(cfg,"qwen3.6",w,s,"test",time.time()+10,lambda:False)["status"],"failed")
    def test_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"import time; time.sleep(30)")
            r=c.run(cfg,"qwen3.6",w,s,"test",time.time()+.3,lambda:False)
            self.assertEqual(r["status"],"timeout")
            self.assertFalse(list(s.glob("prompt-*")))
    def test_changed_launcher_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            cfg,w,s=self.fixture(Path(d),"pass")
            Path(cfg["launcher"]).write_text("changed")
            with self.assertRaises(ValueError): c.launcher_path(cfg)
    def test_unapproved_launcher(self):
        with self.assertRaises(ValueError): c.launcher_path({})
if __name__=="__main__": unittest.main()
