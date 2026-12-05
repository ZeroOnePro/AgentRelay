import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from windows_host_jobs import WindowsHostJobs

class HostJobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.jobs = WindowsHostJobs(Path(self.tmp.name))

    def test_fixed_actions_only(self):
        with self.assertRaises(ValueError):
            self.jobs.submit("Get-ChildItem; arbitrary")
        with self.assertRaises(ValueError):
            self.jobs.submit("disk_usage", 999)
        with self.assertRaises(ValueError):
            self.jobs.status("../escape")

    def test_success_and_utf8_pagination(self):
        j = self.jobs.submit("disk_usage")
        with patch.object(self.jobs, "_command", return_value=[sys.executable, "-c",
                "import sys;sys.stdout.buffer.write('a한글z'.encode())"]):
            done = self.jobs.run(j["id"])
        self.assertEqual(done["state"], "SUCCEEDED")
        self.assertEqual(done["exit_code"], 0)
        self.assertEqual(done["completion_event"]["id"], j["id"])
        first = self.jobs.logs(j["id"], limit=5)
        self.assertEqual(first["text"], "a한")
        second = self.jobs.logs(j["id"], first["next_offset"], 5)
        self.assertEqual(second["text"], "글z")
        self.assertTrue(second["eof"])
        with self.assertRaises(FileExistsError):
            self.jobs.run(j["id"])

    def test_cancel_before_start(self):
        j = self.jobs.submit("task_summary")
        self.jobs.cancel(j["id"])
        with patch.object(self.jobs, "_command") as cmd:
            self.assertEqual(self.jobs.run(j["id"])["state"], "CANCELLED")
            cmd.assert_not_called()

    def test_nonzero_exit(self):
        j = self.jobs.submit("disk_usage")
        with patch.object(self.jobs, "_command", return_value=[sys.executable, "-c","raise SystemExit(7)"]):
            done = self.jobs.run(j["id"])
        self.assertEqual((done["state"], done["exit_code"]), ("FAILED", 7))

    def test_timeout(self):
        j = self.jobs.submit("disk_usage", 1)
        with patch.object(self.jobs, "_command", return_value=[sys.executable, "-c","import time;time.sleep(10)"]):
            self.assertEqual(self.jobs.run(j["id"])["state"], "TIMED_OUT")

if __name__ == "__main__":
    unittest.main()
