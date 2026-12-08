package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

var releaseSHA = regexp.MustCompile(`^[0-9a-f]{40}$`)

type ReleaseTarget struct {
	Kind   string `json:"kind"`
	From   string `json:"from"`
	To     string `json:"to"`
	SHA256 string `json:"sha256"`
}

func releaseHome() (app, config string, err error) {
	home, err := os.UserHomeDir()
	if err != nil {
		return "", "", err
	}
	return filepath.Join(home, ".local/share/agentrelay"), filepath.Join(home, ".config/agentrelay/config.json"), nil
}

func releaseFileHash(path string, limit int64) (string, error) {
	real, err := filepath.EvalSymlinks(path)
	if err != nil || real != path {
		return "", errors.New("release file is not canonical")
	}
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0022 != 0 || info.Size() > limit || info.Size() < 1 || info.Sys().(*syscall.Stat_t).Nlink != 1 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return "", errors.New("untrusted or oversized release file")
	}
	// private release directories are locally controlled, never mounted in chat workspaces.
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, limit+1))
	if err != nil || n != info.Size() {
		return "", errors.New("release file changed")
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func releasePath(app, sha string) (string, error) {
	if !releaseSHA.MatchString(sha) {
		return "", errors.New("invalid release revision")
	}
	dir := filepath.Join(app, "releases", sha)
	for _, p := range []string{app, filepath.Join(app, "releases"), dir} {
		info, err := os.Lstat(p)
		if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 || !localToolPath(p, true) {
			return "", errors.New("release directory not private")
		}
	}
	marker, err := releaseFileHash(filepath.Join(dir, "commit"), 41)
	if err != nil || marker != digest([]byte(sha+"\n")) || !localToolPath(filepath.Join(dir, "agentrelay"), false) {
		return "", errors.New("release not locally staged")
	}
	return dir, nil
}
func releaseLink(app, name string) (string, error) {
	target, err := os.Readlink(filepath.Join(app, name))
	if err != nil {
		return "", err
	}
	sha := filepath.Base(target)
	dir, err := releasePath(app, sha)
	if err != nil || target != dir {
		return "", errors.New("release link is not canonical")
	}
	return sha, nil
}
func releaseTarget(app, kind, to string) (ReleaseTarget, error) {
	var zero ReleaseTarget
	from, err := releaseLink(app, "current")
	if err != nil {
		return zero, err
	}
	if from == to {
		return zero, errors.New("release already active")
	}
	if kind != "activate" && kind != "rollback" {
		return zero, errors.New("unknown release operation")
	}
	if kind == "rollback" {
		previous, err := releaseLink(app, "previous")
		if err != nil || previous != to {
			return zero, errors.New("rollback target changed")
		}
	}
	target, err := releasePath(app, to)
	if err != nil {
		return zero, err
	}
	current, err := releasePath(app, from)
	if err != nil {
		return zero, err
	}
	// The independent broker switches only binaries with identical launcher/service contracts.
	for _, file := range []string{"agentrelay.service", "agentrelay-launch.sh"} {
		a, err := releaseFileHash(filepath.Join(current, file), 64<<10)
		if err != nil {
			return zero, err
		}
		b, err := releaseFileHash(filepath.Join(target, file), 64<<10)
		if err != nil || a != b {
			return zero, errors.New("release requires local installer: service contract differs")
		}
	}
	hash, err := releaseFileHash(filepath.Join(target, "agentrelay"), 128<<20)
	if err != nil {
		return zero, err
	}
	return ReleaseTarget{Kind: kind, From: from, To: to, SHA256: hash}, nil
}
func releaseAllowed(cfg Config, sha string) bool {
	if !cfg.ReleaseMaintenance || !releaseSHA.MatchString(sha) {
		return false
	}
	for _, candidate := range cfg.ReleaseCandidates {
		if candidate == sha {
			return true
		}
	}
	return false
}
func (m *Manager) releaseCatalog() map[string]HostOperation {
	out := map[string]HostOperation{}
	if !m.config.ReleaseMaintenance {
		return out
	}
	app, _, err := releaseHome()
	if err != nil {
		return out
	}
	from, err := releaseLink(app, "current")
	if err != nil {
		return out
	}
	previous, _ := releaseLink(app, "previous")
	candidates := m.config.ReleaseCandidates
	for _, sha := range candidates {
		if sha == from {
			continue
		}
		kind := "activate"
		if sha == previous {
			kind = "rollback"
		}
		if t, err := releaseTarget(app, kind, sha); err == nil {
			out["relay-release-"+sha] = HostOperation{Release: &t, Timeout: 150, Cwd: app, Argv: []string{"agentrelay-release", kind, sha}}
		}
	}
	return out
}
func (m *Manager) releaseOperation(name string) (HostOperation, bool) {
	app, _, err := releaseHome()
	if err != nil || !strings.HasPrefix(name, "relay-release-") {
		return HostOperation{}, false
	}
	sha := strings.TrimPrefix(name, "relay-release-")
	if !releaseAllowed(m.config, sha) {
		return HostOperation{}, false
	}
	kind := "activate"
	if prev, _ := releaseLink(app, "previous"); prev == sha {
		kind = "rollback"
	}
	t, err := releaseTarget(app, kind, sha)
	if err != nil {
		return HostOperation{}, false
	}
	return HostOperation{Release: &t, Timeout: 150, Cwd: app, Argv: []string{"agentrelay-release", kind, sha}}, true
}
func releaseUnit(id string) string { return "agentrelay-release-" + id + ".service" }

// The worker alone writes the terminal result. A separate result file avoids
// cross-process writes to the approval record during restart.
func (m *Manager) releaseResult(a HostAction) HostAction {
	if a.Release == nil || a.Status != "release_running" {
		return a
	}
	var result HostAction
	path := filepath.Join(m.hostDir(), a.ID+".release-result")
	if err := readJSON(path, &result); err == nil && result.ID == a.ID && result.Digest == a.Digest && result.Release != nil && *result.Release == *a.Release && (result.Status == "succeeded" || result.Status == "failed" || result.Status == "recovery_required") {
		return result
	}
	// A missing outcome is never interpreted as success. It remains visible
	// as interrupted if the independent worker is no longer active.
	if timestamp()-a.Decided > 160 {
		a.Status = "recovery_required"
		a.Output = "No durable release result; inspect current release and worker journal before retrying."
	}
	return a
}

// Caller holds manager read lock and hostMu. The child acquires the exclusive
// upgrade lock itself; holding a shared lock across self-restart would deadlock.
func (m *Manager) startRelease(a HostAction, operator, approval string) (HostAction, error) {
	if approval != "once" || !m.config.ReleaseMaintenance || a.Release == nil || !m.hostOperator(operator) {
		return HostAction{}, errors.New("release changes require one-time owner approval")
	}
	current, ok := m.releaseOperation(a.Operation)
	if !ok || hostDigest(current, a.Operation, a.Request, a.Client, a.Reason) != a.Digest || hostDigest(a.HostOperation, a.Operation, a.Request, a.Client, a.Reason) != a.Digest {
		return HostAction{}, errors.New("release changed; request again")
	}
	rows, err := m.hostList()
	if err != nil {
		return HostAction{}, err
	}
	for _, row := range rows {
		row = m.releaseResult(row)
		if row.Status == "release_running" || row.Status == "recovery_required" || row.Status == "running" || row.Status == "cleanup_pending" {
			return HostAction{}, errors.New("another host or release operation is active or needs recovery")
		}
	}
	app, cfgPath, err := releaseHome()
	if err != nil {
		return HostAction{}, err
	}
	cfg, err := loadConfig(cfgPath)
	if err != nil || !releaseAllowed(cfg, a.Release.To) || cfg.State != m.config.State || cfg.Workspace != m.config.Workspace {
		return HostAction{}, errors.New("production release config unavailable")
	}
	executable, err := os.Executable()
	expected := filepath.Join(app, "releases", a.Release.From, "agentrelay")
	if err != nil || executable != expected || !localToolPath(expected, false) {
		return HostAction{}, errors.New("release broker must run from installed current release")
	}
	a.Decided, a.DecidedBy, a.Approval, a.Status = timestamp(), operator, "once", "release_running"
	if err := writeJSON(m.hostPath(a.ID), a); err != nil {
		return HostAction{}, err
	}
	m.audit("", operator, "release_approved", map[string]any{"id": a.ID, "from": a.Release.From, "to": a.Release.To, "sha256": a.Release.SHA256})
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/systemd-run", "--user", "--quiet", "--no-block", "--unit="+releaseUnit(a.ID), "--property=Type=exec", "--property=RuntimeMaxSec=150", "--property=TasksMax=128", "--setenv=HOME="+os.Getenv("HOME"), "--", executable, "__release-worker", cfgPath, a.ID)
	cmd.Env = append(hostEnv(), "HOME="+os.Getenv("HOME"))
	if err := cmd.Run(); err != nil {
		// Ambiguous delivery: do not retry or claim the worker did not start.
		return a, errors.New("worker launch not confirmed; inspect approval result before retrying")
	}
	return a, nil
}

func atomicReleaseLink(app, name, target string) error {
	dir, err := os.MkdirTemp(app, ".release-link.")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	tmp := filepath.Join(dir, "link")
	if err := os.Symlink(target, tmp); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(app, name))
}

// Injected health/restart function keeps the transaction testable without
// restarting the production service from tests.
func switchRelease(app string, t ReleaseTarget, restart func(string) error) error {
	current, err := releaseTarget(app, t.Kind, t.To)
	if err != nil || current != t {
		return errors.New("pinned release changed before activation")
	}
	from, to := filepath.Join(app, "releases", t.From), filepath.Join(app, "releases", t.To)
	oldPrevious, _ := os.Readlink(filepath.Join(app, "previous"))
	if err := atomicReleaseLink(app, "current", to); err != nil {
		return err
	}
	if err := restart(to); err == nil {
		if err := atomicReleaseLink(app, "previous", from); err == nil {
			return nil
		}
	}
	if err := atomicReleaseLink(app, "current", from); err != nil {
		return fmt.Errorf("recovery required: restore current: %w", err)
	}
	if oldPrevious != "" {
		if err := atomicReleaseLink(app, "previous", oldPrevious); err != nil {
			return fmt.Errorf("recovery required: restore previous: %w", err)
		}
	}
	if err := restart(from); err != nil {
		return fmt.Errorf("recovery required: restore service: %w", err)
	}
	return errors.New("activation failed; previous service restored")
}

func releaseCommand(timeout time.Duration, argv ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Env = append(hostEnv(), "HOME="+os.Getenv("HOME"))
	var out hostOutput
	cmd.Stdout = &out
	cmd.Stderr = &out
	err := cmd.Run()
	return strings.TrimSpace(out.buffer.String()), err
}
func restartRelease(path string, cfg Config) error {
	if _, err := releaseCommand(38*time.Second, "/usr/bin/systemctl", "--user", "restart", "agentrelay.service"); err != nil {
		return err
	}
	deadline := time.Now().Add(12 * time.Second)
	client := &http.Client{Timeout: time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	for time.Now().Before(deadline) {
		pid, err := releaseCommand(2*time.Second, "/usr/bin/systemctl", "--user", "show", "--property=MainPID", "--value", "agentrelay.service")
		actual, linkErr := os.Readlink("/proc/" + pid + "/exe")
		if err == nil && linkErr == nil && actual == filepath.Join(path, "agentrelay") {
			response, err := client.Post("http://127.0.0.1:8771/mcp", "application/json", strings.NewReader("{}"))
			if err == nil {
				response.Body.Close()
				if response.StatusCode == 401 && releaseDashboardHealthy(client, cfg) {
					return nil
				}
			}
		}
		time.Sleep(300 * time.Millisecond)
	}
	return errors.New("release process or anonymous MCP rejection not healthy")
}
func releaseDashboardHealthy(client *http.Client, cfg Config) bool {
	if cfg.LocalDashboardPort != 0 {
		resp, err := client.Get(fmt.Sprintf("http://127.0.0.1:%d/dashboard", cfg.LocalDashboardPort))
		if err != nil {
			return false
		}
		resp.Body.Close()
		if resp.StatusCode != 200 {
			return false
		}
	}
	if cfg.TailnetDashboard != nil {
		// No forged proxy identity: the unauthenticated backend must reject.
		resp, err := client.Get(fmt.Sprintf("http://127.0.0.1:%d/dashboard", cfg.TailnetDashboard.Port))
		if err != nil {
			return false
		}
		resp.Body.Close()
		if resp.StatusCode != 403 {
			return false
		}
	}
	return true
}
func releaseWorker(cfgPath, id string) error {
	app, expected, err := releaseHome()
	if err != nil || cfgPath != expected || !idPattern.MatchString(id) || os.Geteuid() == 0 {
		return errors.New("invalid release worker configuration")
	}
	cfg, err := loadConfig(cfgPath)
	if err != nil || !cfg.ReleaseMaintenance || cfg.HostOperations == nil || cfg.TailnetDashboard == nil {
		return errors.New("release maintenance disabled")
	}
	dir := filepath.Join(cfg.State, ".host-operations")
	if err := privateDir(dir); err != nil {
		return err
	}
	var a HostAction
	if err := readJSON(filepath.Join(dir, id+".json"), &a); err != nil || a.ID != id || a.Release == nil || a.Status != "release_running" || a.Approval != "once" || a.DecidedBy != "tailnet:"+cfg.TailnetDashboard.UserLogin || hostDigest(a.HostOperation, a.Operation, a.Request, a.Client, a.Reason) != a.Digest {
		return errors.New("approved release request unavailable")
	}
	resultPath := filepath.Join(dir, id+".release-result")
	if _, err := os.Lstat(resultPath); !errors.Is(err, os.ErrNotExist) {
		return errors.New("release worker already finished or result path unavailable")
	}
	// Exclusive lock rejects active jobs and prevents new jobs through restart.
	guard, err := os.OpenFile(filepath.Join(cfg.State, "upgrade.lock"), os.O_CREATE|os.O_RDWR, 0600)
	finish := func(err error) error {
		code := 0
		a.Status = "succeeded"
		a.Output = "Pinned release activated and verified"
		if err != nil {
			code = 1
			a.Status = "failed"
			a.Output = err.Error()
			if strings.HasPrefix(a.Output, "recovery required:") {
				a.Status = "recovery_required"
			}
		}
		a.ExitCode = &code
		a.Finished = timestamp()
		if writeErr := writeJSON(resultPath, a); writeErr != nil {
			return errors.Join(err, writeErr)
		}
		return err
	}
	if err != nil {
		return finish(err)
	}
	defer guard.Close()
	if err := unix.Flock(int(guard.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		return finish(errors.New("active jobs hold upgrade lock; no release changed"))
	}
	// Serialize even retries against the local installer.
	install, err := os.OpenFile(filepath.Join(app, "install.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return finish(err)
	}
	defer install.Close()
	if err := unix.Flock(int(install.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		return finish(errors.New("local installer active; no release changed"))
	}
	target, err := releaseTarget(app, a.Release.Kind, a.Release.To)
	if err != nil || !releaseAllowed(cfg, a.Release.To) || target != *a.Release {
		return finish(errors.New("approved release no longer matches"))
	}
	targetBinary := filepath.Join(app, "releases", target.To, "agentrelay")
	state, err := releaseCommand(8*time.Second, targetBinary, "--config", cfgPath, "--print-state")
	if err != nil || state != cfg.State {
		return finish(errors.New("target release configuration incompatible"))
	}
	return finish(switchRelease(app, target, func(path string) error { return restartRelease(path, cfg) }))
}
