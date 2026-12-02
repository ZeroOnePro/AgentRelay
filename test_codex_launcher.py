import json
import unittest
from codex_launcher import valid_request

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
