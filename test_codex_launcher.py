import json
import unittest
from codex_launcher import valid_request, main
from unittest.mock import patch, MagicMock
from pathlib import Path
import tempfile

class RelayTests(unittest.TestCase):
    def test_inference(self):
        for p in ('/api/chat','/api/generate','/v1/responses','/v1/chat/completions'):
            valid_request('POST',p,json.dumps({'model':'qwen-test','stream':True}).encode(),'qwen-test')
        valid_request('GET','/api/tags',b'','qwen-test')
        valid_request('POST','/api/show',b'{"name":"qwen-test"}','qwen-test')
    def test_denied(self):
        for path in ('/api/pull','/api/delete','/api/create','/api/push','/api/copy','/api/chat?x=1','http://127.0.0.1:8769/mcp','/mcp','/api/web_search'):
            with self.subTest(path=path),self.assertRaises(ValueError):
                valid_request('POST',path,b'{"model":"qwen-test"}','qwen-test')
    def test_model_pin(self):
        for body in (b'{"model":"other"}',b'{"model":"qwen-test","name":"other"}',b'{}',b'[]'):
            with self.assertRaises(ValueError):valid_request('POST','/api/chat',body,'qwen-test')

    def test_loopback_initialized_by_bwrap_no_extra_privilege(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            work=root/"work";work.mkdir(mode=0o700)
            session=root/"session";session.mkdir(mode=0o700)
            with patch("codex_launcher.local_config",return_value=(Path("/usr/bin/codex"),"qwen-test",32768)),patch("codex_launcher.shutil.which",return_value="/usr/bin/tool"),patch("codex_launcher.subprocess.run") as run:
                run.return_value.returncode=0
                rc=main(["launcher",str(work),str(session),"--","exec","--oss","--local-provider","ollama","--model","qwen-test","-"])
                self.assertEqual(rc,0)
                cmd=run.call_args.args[0]
                self.assertIn("--unshare-all",cmd)
                self.assertIn("--cap-drop",cmd)
                self.assertNotIn("--cap-add",cmd)
                shell=cmd[cmd.index("-c")+1]
                self.assertNotIn("ip link",shell)
                self.assertIn("/api/version",shell)
                self.assertIn("exit 125",shell)
                self.assertIn("model_context_window=32768",cmd)
                self.assertIn("model_auto_compact_token_limit=24576",cmd)
