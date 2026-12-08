package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func releaseFixture(t *testing.T) (string, string, string) {
	t.Helper()
	// CI runners can create TempDir under a permissive umask or a symlinked
	// temporary root. Create the actual application directory privately at a
	// canonical path, just like the production install.
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	app := filepath.Join(root, "app")
	if err := os.Mkdir(app, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(app, "releases"), 0700); err != nil {
		t.Fatal(err)
	}
	from, to := strings.Repeat("a", 40), strings.Repeat("b", 40)
	for _, sha := range []string{from, to} {
		dir := filepath.Join(app, "releases", sha)
		if err := os.Mkdir(dir, 0700); err != nil {
			t.Fatal(err)
		}
		for name, data := range map[string]string{"commit": sha + "\n", "agentrelay.service": "service", "agentrelay-launch.sh": "launcher", "agentrelay": "binary-" + sha} {
			if err := os.WriteFile(filepath.Join(dir, name), []byte(data), 0700); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := os.Symlink(filepath.Join(app, "releases", from), filepath.Join(app, "current")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(app, "releases", to), filepath.Join(app, "previous")); err != nil {
		t.Fatal(err)
	}
	return app, from, to
}
func TestReleaseSwitch(t *testing.T) {
	app, from, to := releaseFixture(t)
	target, err := releaseTarget(app, "rollback", to)
	if err != nil {
		t.Fatal(err)
	}
	count := 0
	restart := func(path string) error {
		count++
		if filepath.Base(path) != to {
			t.Fatal("wrong target")
		}
		return nil
	}
	if err := switchRelease(app, target, restart); err != nil {
		t.Fatal(err)
	}
	if current, _ := releaseLink(app, "current"); current != to {
		t.Fatal("current not switched")
	}
	if previous, _ := releaseLink(app, "previous"); previous != from || count != 1 {
		t.Fatal("previous not saved")
	}
	if err := switchRelease(app, target, restart); err == nil {
		t.Fatal("stale target accepted")
	}
}
func TestReleaseSwitchRestoresFailure(t *testing.T) {
	app, from, to := releaseFixture(t)
	target, err := releaseTarget(app, "rollback", to)
	if err != nil {
		t.Fatal(err)
	}
	count := 0
	err = switchRelease(app, target, func(path string) error {
		count++
		if filepath.Base(path) == to {
			return errors.New("failed health")
		}
		if filepath.Base(path) != from {
			t.Fatal("unexpected recovery target")
		}
		return nil
	})
	if err == nil || !strings.Contains(err.Error(), "restored") || count != 2 {
		t.Fatalf("restore failed: %v %d", err, count)
	}
	if current, _ := releaseLink(app, "current"); current != from {
		t.Fatal("current not restored")
	}
	if previous, _ := releaseLink(app, "previous"); previous != to {
		t.Fatal("previous not preserved")
	}
}
func TestReleaseRejectsChangedTarget(t *testing.T) {
	app, _, to := releaseFixture(t)
	target, err := releaseTarget(app, "rollback", to)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "releases", to, "agentrelay"), []byte("changed"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := switchRelease(app, target, func(string) error { t.Fatal("changed target executed"); return nil }); err == nil {
		t.Fatal("changed target accepted")
	}
	if err := os.WriteFile(filepath.Join(app, "releases", to, "agentrelay.service"), []byte("different unit"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := releaseTarget(app, "rollback", to); err == nil {
		t.Fatal("changed service accepted")
	}
	if _, err := releasePath(app, "../outside"); err == nil {
		t.Fatal("path traversal accepted")
	}
	if (HostOperation{Release: &target, AllowAlways: true}).alwaysEligible() {
		t.Fatal("release can be auto-approved")
	}
}
func TestReleaseResultSurvivesRestart(t *testing.T) {
	dir := t.TempDir()
	cfg := Config{Workspace: filepath.Join(dir, "work"), State: filepath.Join(dir, "state"), Workers: 1}
	m, err := openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	if err := privateDir(m.hostDir()); err != nil {
		t.Fatal(err)
	}
	a := HostAction{HostOperation: HostOperation{Release: &ReleaseTarget{Kind: "activate", From: strings.Repeat("a", 40), To: strings.Repeat("b", 40), SHA256: strings.Repeat("c", 64)}}, ID: newID(), Status: "release_running", Digest: "fixture", Decided: timestamp()}
	if err := writeJSON(m.hostPath(a.ID), a); err != nil {
		t.Fatal(err)
	}
	if m.releaseResult(a).Status != "release_running" {
		t.Fatal("running record lost")
	}
	m.Close()
	m, err = openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	defer m.Close()
	result := a
	result.Status = "succeeded"
	code := 0
	result.ExitCode = &code
	result.Finished = timestamp()
	if err := writeJSON(filepath.Join(m.hostDir(), a.ID+".release-result"), result); err != nil {
		t.Fatal(err)
	}
	if got := m.releaseResult(a); got.Status != "succeeded" || got.ExitCode == nil || *got.ExitCode != 0 {
		t.Fatalf("result not restored: %+v", got)
	}
}

func TestReleaseCandidatesExplicit(t *testing.T) {
	a, b := strings.Repeat("a", 40), strings.Repeat("b", 40)
	cfg := Config{ReleaseMaintenance: true, ReleaseCandidates: []string{a}}
	if !releaseAllowed(cfg, a) || releaseAllowed(cfg, b) || releaseAllowed(cfg, "../outside") {
		t.Fatal("release allowlist failed")
	}
	cfg.ReleaseMaintenance = false
	if releaseAllowed(cfg, a) {
		t.Fatal("disabled broker allowed candidate")
	}
}

func TestReleaseRejectsNonPrivateDirectory(t *testing.T) {
	app, _, to := releaseFixture(t)
	if err := os.Chmod(app, 0755); err != nil {
		t.Fatal(err)
	}
	if _, err := releaseTarget(app, "rollback", to); err == nil {
		t.Fatal("non-private application directory accepted")
	}
}
