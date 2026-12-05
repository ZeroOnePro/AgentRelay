"""Test the deploy/rollback state machine with fake services in a temporary home."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

class DeployTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        self.home=root/'home';self.home.mkdir()
        self.src=root/'source';self.src.mkdir()
        self.dest=self.home/'.local/share/wsl-dev-harness'
        (self.dest/'.venv/bin').mkdir(parents=True)
        self.bin=root/'bin';self.bin.mkdir()
        self.files=('server.py','probe.py','test_server.py','configure.py','requirements.txt','start-server.sh','start-tunnel.sh','codex_runtime.py','gpt_supervisor.py','task_finalizer.py','codex_controller.py','test_codex_runtime.py','test_gpt_supervisor.py','test_task_finalizer.py','test_codex_controller.py','codex_launcher.py','test_codex_launcher.py',
                    'dashboard_events.py','test_dashboard_events.py','dashboard_auth.py','dashboard_api.py','dashboard_graph.py','dashboard_commands.py','test_dashboard_api.py','test_dashboard_commands.py','dashboard_static/index.html','dashboard_static/app.css','dashboard_static/app.js','dashboard_static/api.js','dashboard_static/flow.js','dashboard_static/inspector.js')
        (self.dest/'dashboard_static').mkdir()
        for name in self.files:
            (self.dest/name).write_text('old '+name)
        self.script(self.dest/'.venv/bin/python',"""#!/bin/bash
if [[ "$1" == "-" ]]; then cat >/dev/null; exit 0; fi
if [[ "$1" == "-m" ]]; then
  [[ -n "$DEV_HARNESS_CONFIG" && -f "$DEV_HARNESS_CONFIG" && "$DEV_HARNESS_CONFIG" != "$HOME/.config/wsl-dev-harness/config.json" ]] || exit 71
  [[ -d "$DEV_HARNESS_WORKSPACE" && -d "$DEV_HARNESS_STATE" && -z "$DEV_HARNESS_PROJECTS" ]] || exit 72
  if [[ "$FAIL_TESTS" == 1 ]]; then exit 1; fi
  exit 0
fi
if [[ "$FAIL_NEW_PROBE" == 1 ]] && grep -q '^new ' "$1"; then exit 1; fi
exit 0
""")
        self.script(self.bin/'systemctl','#!/bin/bash\nexit 0\n')
        self.script(self.bin/'sleep','#!/bin/bash\nexit 0\n')
        self.script(self.bin/'curl','#!/bin/bash\nprintf ready\n')
        health=self.home/'.local/share/openai-tunnel/health.url'
        health.parent.mkdir(parents=True)
        health.write_text('http://127.0.0.1:12345')
        shutil.copy2(Path(__file__).with_name('deploy.sh'),self.src/'deploy.sh')
        self.script(self.src/'upgrade.sh',"""#!/bin/bash
set -e
d="$HOME/.local/share/wsl-dev-harness"
mkdir -p "$d/dashboard_static"
for f in server.py probe.py test_server.py configure.py requirements.txt start-server.sh start-tunnel.sh codex_runtime.py gpt_supervisor.py task_finalizer.py codex_controller.py test_codex_runtime.py test_gpt_supervisor.py test_task_finalizer.py test_codex_controller.py codex_launcher.py test_codex_launcher.py dashboard_events.py test_dashboard_events.py dashboard_auth.py dashboard_api.py dashboard_graph.py dashboard_commands.py test_dashboard_api.py test_dashboard_commands.py dashboard_static/index.html dashboard_static/app.css dashboard_static/app.js dashboard_static/api.js dashboard_static/flow.js dashboard_static/inspector.js; do
  echo "new $f" > "$d/$f"
done
if [[ "$FAIL_UPGRADE" == 1 ]]; then exit 1; fi
""")
    def script(self,path,content):
        path.write_text(content);path.chmod(0o700)
    def deploy(self,**extra):
        env=dict(os.environ,HOME=str(self.home),PATH=str(self.bin)+':/usr/bin:/bin',**extra)
        return subprocess.run(['bash',str(self.src/'deploy.sh')],env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=20)
    def assert_release(self,version):
        for name in self.files:
            self.assertEqual((self.dest/name).read_text().strip(),version+' '+name)
    def test_deploy_success(self):
        r=self.deploy()
        self.assertEqual(r.returncode,0,r.stdout)
        self.assert_release('new')
        self.assertIn('Deployment complete',r.stdout)
    def test_first_upgrade_installs_dashboard_files_from_real_upgrade_script(self):
        names = self.files[self.files.index("dashboard_auth.py"):]
        for name in names:
            (self.dest / name).unlink()
        (self.src / "dashboard_static").mkdir()
        for name in self.files:
            (self.src / name).write_text("new " + name)
        shutil.copy2(Path(__file__).with_name("upgrade.sh"), self.src / "upgrade.sh")
        (self.home / "test-service-active").touch()
        self.script(self.bin / "systemctl", '''#!/bin/bash
case "$2" in
  is-active) [[ -f "$HOME/test-service-active" ]] ;;
  stop) rm -f "$HOME/test-service-active" ;;
  start) touch "$HOME/test-service-active" ;;
esac
''')
        r = self.deploy()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assert_release("new")
        for name in names:
            self.assertEqual((self.dest / name).stat().st_mode & 0o777, 0o600)

    def test_preflight_unit_failure_keeps_live_release_and_allows_drain_recovery(self):
        r=self.deploy(FAIL_TESTS='1')
        self.assertNotEqual(r.returncode,0,r.stdout)
        self.assert_release('old')
        self.assertIn('PREFLIGHT_FAILED:',r.stdout)
        self.assertFalse(list(self.dest.parent.glob(self.dest.name+'.rollback.*')))

    def test_rollback_on_failed_probe(self):
        r=self.deploy(FAIL_NEW_PROBE='1')
        self.assertNotEqual(r.returncode,0,r.stdout)
        self.assert_release('old')
        self.assertIn('ROLLBACK_OK',r.stdout)
    def test_rollback_on_partial_upgrade(self):
        r=self.deploy(FAIL_UPGRADE='1')
        self.assertNotEqual(r.returncode,0,r.stdout)
        self.assert_release('old')
        self.assertIn('ROLLBACK_OK',r.stdout)

    def test_first_upgrade_rollback_removes_only_new_files(self):
        for name in self.files[7:]:(self.dest/name).unlink()
        (self.dest/'unrelated').write_text('keep')
        r=self.deploy(FAIL_NEW_PROBE='1')
        self.assertIn('ROLLBACK_OK',r.stdout)
        for name in self.files[:7]:self.assertEqual((self.dest/name).read_text(),'old '+name)
        for name in self.files[7:]:self.assertFalse((self.dest/name).exists())
        self.assertEqual((self.dest/'unrelated').read_text(),'keep')

if __name__=='__main__':unittest.main()
