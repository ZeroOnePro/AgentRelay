import ast
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest

# Load the exact pure diagnostic from source without starting the MCP server.
tree = ast.parse((Path(__file__).resolve().parents[1]/"server.py").read_text())
node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "fifa_lan_login_guard_status")
exec(compile(ast.Module(body=[node], type_ignores=[]), "server.py", "exec"))

class LoginGuardStatusTests(unittest.TestCase):
    def test_read_only_status_and_invalid_input(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            ledger = root/"login-attempts.json"
            self.assertEqual(fifa_lan_login_guard_status(root, 100000), {"status":"available"})
            for data, expected in [([100000],{"status":"cooldown_active","retry_after_seconds":3599}),([float("nan")],{"status":"unavailable"}),([100002],{"status":"unavailable"})]:
                ledger.write_text(json.dumps(data))
                ledger.chmod(0o600)
                before=ledger.read_bytes()
                self.assertEqual(fifa_lan_login_guard_status(root,100001),expected)
                self.assertEqual(ledger.read_bytes(),before)
            ledger.write_text(json.dumps([100000,103600,107200]))
            self.assertEqual(fifa_lan_login_guard_status(root,110800),{"status":"cooldown_active","retry_after_seconds":75600})
            ledger.chmod(0o644)
            self.assertEqual(fifa_lan_login_guard_status(root,110800),{"status":"unavailable"})
            ledger.unlink()
            ledger.symlink_to(root/"not-present")
            self.assertEqual(fifa_lan_login_guard_status(root,110800),{"status":"unavailable"})
