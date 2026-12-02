import tempfile
from pathlib import Path
import unittest
import task_finalizer as f

class FinalizerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.id="a"*32
        self.work,self.session=f.create(self.root,self.id)
        (self.work/"scratch").write_text("temp")
        (self.session/"events.jsonl").write_text("evidence")
        self.kw=dict(terminal="succeeded",export_verified=True,active_references=[],recovery_required=False)
    def tearDown(self):self.tmp.cleanup()
    def finish(self,**kw):return f.finalize(self.root,self.id,**(self.kw|kw))
    def test_dry_run(self):
        self.assertEqual(self.finish()["state"],"ready")
        self.assertTrue(self.work.exists())
    def test_success_idempotent(self):
        self.assertEqual(self.finish(dry_run=False)["removed"],["work"])
        self.assertFalse(self.work.exists())
        self.assertTrue((self.session/"events.jsonl").exists())
        self.assertEqual(self.finish(dry_run=False)["removed"],[])
    def test_active(self):
        self.assertEqual(self.finish(active_references=["job"],dry_run=False)["state"],"retained")
        self.assertTrue(self.work.exists())
    def test_unverified(self):
        self.assertEqual(self.finish(export_verified=False,dry_run=False)["state"],"retained")
    def test_failure_recovery(self):
        self.assertEqual(self.finish(terminal="failed",recovery_required=True,dry_run=False)["state"],"retained")
    def test_cancelled(self):
        self.assertEqual(self.finish(terminal="cancelled",export_verified=False,dry_run=False)["state"],"cleaned")
    def test_workspace_replacement(self):
        self.work.rename(self.work.with_name("old"))
        self.work.mkdir(mode=0o700)
        with self.assertRaises(ValueError):self.finish(dry_run=False)
    def test_symlink_escape(self):
        other=self.root/"unrelated";other.mkdir()
        (other/"keep").write_text("user")
        (self.work/"link").symlink_to(other,target_is_directory=True)
        self.finish(dry_run=False)
        self.assertTrue((other/"keep").exists())
    def test_invalid_task(self):
        with self.assertRaises(ValueError):f.finalize(self.root,"../other",**self.kw)
if __name__=="__main__":unittest.main()
