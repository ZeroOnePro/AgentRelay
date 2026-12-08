package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	"golang.org/x/sys/unix"
)

type HostOperation struct {
	Argv        []string       `json:"argv"`
	Cwd         string         `json:"cwd"`
	Timeout     int            `json:"timeout_seconds"`
	AllowAlways bool           `json:"allow_always,omitempty"`
	Release     *ReleaseTarget `json:"release,omitempty"`
}

type HostOperationsConfig struct {
	TailnetApproval bool                     `json:"tailnet_approval"`
	Operations      map[string]HostOperation `json:"operations"`
}

func (c *HostOperationsConfig) validate(work, state string) error {
	if !c.TailnetApproval || len(c.Operations) == 0 || len(c.Operations) > 16 {
		return errors.New("explicitly enable Tailscale approval and configure 1–16 fixed host operations")
	}
	for name, op := range c.Operations {
		if !projectPattern.MatchString(name) || checkArgs(op.Argv) != nil || len(op.Argv) > 16 || op.Timeout < 1 || op.Timeout > 120 {
			return errors.New("invalid host operation definition")
		}
		if op.Release != nil || strings.HasPrefix(name, "relay-release-") {
			return errors.New("release operations are reserved for the staged release broker")
		}
		if op.AllowAlways && !op.alwaysEligible() {
			return errors.New("always allow is limited to fixed AgentRelay service status queries")
		}
		for _, arg := range op.Argv {
			if len(arg) > 512 || !validText([]byte(arg)) {
				return errors.New("invalid host argument")
			}
		}
		if !filepath.IsAbs(op.Argv[0]) || !filepath.IsAbs(op.Cwd) || !localToolPath(op.Argv[0], false) || !localToolPath(op.Cwd, true) {
			return errors.New("host operation requires canonical trusted executable and directory")
		}
		for _, root := range []string{work, state} {
			if within(op.Argv[0], root) || within(op.Cwd, root) || within(root, op.Cwd) {
				return errors.New("host operation must be separate from managed files and state")
			}
		}
	}
	return nil
}

type HostAction struct {
	HostOperation
	ID        string  `json:"id"`
	Request   string  `json:"request_id"`
	Operation string  `json:"operation"`
	Client    string  `json:"client"`
	Reason    string  `json:"reason"`
	Digest    string  `json:"digest"`
	Status    string  `json:"status"`
	Created   float64 `json:"created_at"`
	Decided   float64 `json:"decided_at,omitempty"`
	DecidedBy string  `json:"decided_by,omitempty"`
	Approval  string  `json:"approval,omitempty"`
	Finished  float64 `json:"finished_at,omitempty"`
	ExitCode  *int    `json:"exit_code,omitempty"`
	Output    string  `json:"output,omitempty"`
}

func (m *Manager) hostDir() string           { return filepath.Join(m.config.State, ".host-operations") }
func (m *Manager) hostPath(id string) string { return filepath.Join(m.hostDir(), id+".json") }
func (m *Manager) hostRead(id string) (HostAction, error) {
	var a HostAction
	if !idPattern.MatchString(id) {
		return a, errors.New("unknown operation request")
	}
	err := readJSON(m.hostPath(id), &a)
	if err != nil || a.ID != id {
		return HostAction{}, errors.New("unknown operation request")
	}
	return a, nil
}
func (m *Manager) hostList() ([]HostAction, error) {
	rows := []HostAction{}
	files, err := os.ReadDir(m.hostDir())
	if err != nil {
		return rows, err
	}
	for _, f := range files {
		id, ok := strings.CutSuffix(f.Name(), ".json")
		if !ok || !idPattern.MatchString(id) || !f.Type().IsRegular() {
			continue
		}
		a, err := m.hostRead(id)
		if err != nil {
			return rows, err
		}
		rows = append(rows, a)
	}
	sort.Slice(rows, func(i, j int) bool { return rows[i].Created > rows[j].Created })
	return rows, nil
}
func (m *Manager) recoverHostOperations() error {
	if m.config.HostOperations == nil {
		if _, err := os.Lstat(m.hostDir()); errors.Is(err, os.ErrNotExist) {
			return nil
		}
	}
	if err := privateDir(m.hostDir()); err != nil {
		return err
	}
	rows, err := m.hostList()
	if err != nil {
		return err
	}
	for _, a := range rows {
		if a.Release != nil {
			continue
		} // Independent release worker survives service restart.
		if a.Status != "running" && a.Status != "cleanup_pending" {
			continue
		}
		if !scopeGone(a.ID) {
			stopScope(a.ID)
			if !scopeGone(a.ID) {
				return errors.New("host operation scope still active")
			}
		}
		a.Status = "interrupted"
		a.Finished = timestamp()
		if err := writeJSON(m.hostPath(a.ID), a); err != nil {
			return err
		}
	}
	return nil
}

func hostDigest(op HostOperation, name, request, client, reason string) string {
	data, _ := json.Marshal([]any{op, name, request, client, reason})
	return digest(data)
}
func (m *Manager) hostRequest(name, request, client, reason string) (HostAction, error) {
	var zero HostAction
	cfg := m.config.HostOperations
	if cfg == nil || client == "" {
		return zero, errors.New("host operations disabled")
	}
	if !requestPattern.MatchString(request) || strings.TrimSpace(reason) == "" || len(reason) > 1000 || !validText([]byte(reason)) {
		return zero, errors.New("invalid named operation request")
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	if m.lifetime.Err() != nil {
		return zero, errors.New("AgentRelay is stopping")
	}
	m.hostMu.Lock()
	defer m.hostMu.Unlock()
	rows, err := m.hostList()
	if err != nil {
		return zero, err
	}
	for _, a := range rows {
		if a.Client == client && a.Request == request {
			if a.Operation != name || a.Reason != reason {
				return zero, errors.New("request ID already used for different inputs")
			}
			// An identical release retry must resolve the original pinned record even after restart.
			if a.Release == nil {
				op, ok := cfg.Operations[name]
				if !ok || hostDigest(op, name, request, client, reason) != a.Digest {
					return zero, errors.New("request ID already used for different inputs")
				}
			}
			return m.releaseResult(a), nil
		}
	}
	// Do not discard retained decisions or silently reuse an old request ID.
	if len(rows) >= 128 {
		return zero, errors.New("host operation history full; local review required")
	}
	op, ok := cfg.Operations[name]
	if !ok && m.config.ReleaseMaintenance {
		op, ok = m.releaseOperation(name)
	}
	if !ok {
		return zero, errors.New("unknown named operation")
	}
	hash := hostDigest(op, name, request, client, reason)
	a := HostAction{HostOperation: op, ID: newID(), Request: request, Operation: name, Client: client, Reason: reason, Digest: hash, Status: "pending", Created: timestamp()}
	if op.alwaysEligible() {
		grants, err := m.hostGrants()
		if err != nil {
			return zero, err
		}
		if grant, ok := m.matchHostGrant(a, grants); ok {
			guard, err := m.hostGuard(a)
			if err != nil {
				return zero, err
			}
			a.Decided, a.DecidedBy, a.Approval, a.Status = timestamp(), grant.Operator, "automatic", "running"
			if err := writeJSON(m.hostPath(a.ID), a); err != nil {
				guard.Close()
				return zero, err
			}
			m.audit("", client, "host_requested", map[string]any{"id": a.ID, "operation": name, "digest": hash})
			m.audit("", grant.Operator, "host_auto_approved", map[string]any{"id": a.ID, "grant": grant.ID})
			m.jobs.Add(1)
			go m.runHost(a, guard)
			return a, nil
		}
	}
	if err := writeJSON(m.hostPath(a.ID), a); err != nil {
		return zero, err
	}
	m.audit("", client, "host_requested", map[string]any{"id": a.ID, "operation": name, "digest": hash})
	return a, nil
}
func (m *Manager) hostGet(id, client string) (HostAction, error) {
	m.hostMu.Lock()
	defer m.hostMu.Unlock()
	a, err := m.hostRead(id)
	if m.config.HostOperations == nil || err != nil || a.Client != client || client == "" {
		return HostAction{}, errors.New("unknown operation request")
	}
	return m.releaseResult(a), nil
}

// hostGuard is called with m.mu read-locked and hostMu held.
func (m *Manager) hostGuard(a HostAction) (*os.File, error) {
	current, ok := m.config.HostOperations.Operations[a.Operation]
	if !ok || hostDigest(a.HostOperation, a.Operation, a.Request, a.Client, a.Reason) != a.Digest ||
		hostDigest(current, a.Operation, a.Request, a.Client, a.Reason) != a.Digest ||
		m.config.HostOperations.validate(m.config.Workspace, m.config.State) != nil {
		return nil, errors.New("operation definition changed; request again")
	}
	rows, err := m.hostList()
	if err != nil {
		return nil, err
	}
	for _, row := range rows {
		row = m.releaseResult(row)
		if row.Status == "running" || row.Status == "cleanup_pending" || row.Status == "release_running" {
			return nil, errors.New("another host operation is running or needs cleanup")
		}
	}
	guard, err := os.OpenFile(filepath.Join(m.config.State, "upgrade.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err := unix.Flock(int(guard.Fd()), unix.LOCK_SH|unix.LOCK_NB); err != nil {
		guard.Close()
		return nil, errors.New("AgentRelay is draining for an upgrade")
	}
	return guard, nil
}
func (m *Manager) hostDecide(id, hash, operator, approval string) (HostAction, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	m.hostMu.Lock()
	defer m.hostMu.Unlock()
	a, err := m.hostRead(id)
	if m.config.HostOperations == nil || err != nil || a.Status != "pending" || a.Digest != hash || m.lifetime.Err() != nil || !m.hostOperator(operator) {
		return HostAction{}, errors.New("request is unavailable or changed")
	}
	if approval != "once" && approval != "always" && approval != "deny" {
		return HostAction{}, errors.New("invalid approval mode")
	}
	if a.Release != nil && approval != "deny" {
		return m.startRelease(a, operator, approval)
	}
	var guard *os.File
	if approval != "deny" {
		if approval == "always" && !a.alwaysEligible() {
			return HostAction{}, errors.New("always allow is unavailable for this operation")
		}
		guard, err = m.hostGuard(a)
		if err != nil {
			return HostAction{}, err
		}
		if approval == "always" {
			if err := m.saveHostGrant(a, operator); err != nil {
				guard.Close()
				return HostAction{}, err
			}
		}
	}
	a.Decided, a.DecidedBy, a.Approval = timestamp(), operator, approval
	a.Status = "denied"
	if guard != nil {
		a.Status = "running"
	} else {
		a.Finished = a.Decided
	}
	if err := writeJSON(m.hostPath(a.ID), a); err != nil {
		if guard != nil {
			guard.Close()
		}
		return HostAction{}, err
	}
	m.audit("", operator, "host_decided", map[string]any{"id": id, "approval": approval, "digest": hash})
	if guard != nil {
		m.jobs.Add(1)
		go m.runHost(a, guard)
	}
	return a, nil
}

type hostOutput struct {
	buffer    bytes.Buffer
	truncated bool
}

func (b *hostOutput) Write(p []byte) (int, error) {
	n := min(len(p), max(0, 32*1024-b.buffer.Len()))
	_, _ = b.buffer.Write(p[:n])
	if n < len(p) {
		b.truncated = true
	}
	return len(p), nil
}
func (m *Manager) runHost(a HostAction, guard *os.File) {
	defer m.jobs.Done()
	defer guard.Close()
	ctx, cancel := context.WithTimeout(m.lifetime, time.Duration(a.Timeout)*time.Second)
	defer cancel()
	// Fixed locally configured argv only. Separate user scope bounds and reaps descendants.
	args := []string{"--user", "--scope", "--quiet", "--unit=" + scopeUnit(a.ID), "--property=TasksMax=128", "--property=RuntimeMaxSec=" + strconv.Itoa(a.Timeout+5), "--"}
	args = append(args, a.Argv...)
	cmd := exec.CommandContext(ctx, "/usr/bin/systemd-run", args...)
	cmd.Dir = a.Cwd
	cmd.Env = append(hostEnv(), "HOME="+os.Getenv("HOME"))
	cmd.WaitDelay = time.Second
	var out hostOutput
	cmd.Stdout = &out
	cmd.Stderr = &out
	err := cmd.Run()
	if !scopeGone(a.ID) {
		stopScope(a.ID)
	}
	code := 0
	a.Status = "succeeded"
	if err != nil {
		code = 1
		a.Status = "failed"
		var failure *exec.ExitError
		if errors.As(err, &failure) {
			code = failure.ExitCode()
		}
	}
	if ctx.Err() != nil {
		a.Status = contextStatus(ctx)
		if code == 0 {
			code = 1
		}
	}
	if !scopeGone(a.ID) {
		a.Status = "cleanup_pending"
	}
	a.ExitCode = &code
	a.Finished = timestamp()
	a.Output = strings.ToValidUTF8(out.buffer.String(), "�")
	if out.truncated {
		a.Output += "\n[output truncated]"
	}
	if err != nil {
		a.Output += "\n" + err.Error()
	}
	m.hostMu.Lock()
	defer m.hostMu.Unlock()
	if err := writeJSON(m.hostPath(a.ID), a); err != nil {
		m.audit("", "operator", "host_record_failed", map[string]any{"id": a.ID})
		return
	}
	m.audit("", a.Client, "host_finished", map[string]any{"id": a.ID, "status": a.Status, "exit_code": code})
}

func registerHostTools(s *mcp.Server, m *Manager) {
	if m.config.HostOperations == nil {
		return
	}
	register(s, "chat_host_operations", "List fixed locally configured host operations. No arbitrary arguments or approval.", func(ctx context.Context, _ struct{}) (map[string]HostOperation, error) {
		if actor(ctx) == "" {
			return nil, errors.New("authentication required")
		}
		catalog := make(map[string]HostOperation)
		for name, op := range m.config.HostOperations.Operations {
			catalog[name] = op
		}
		if m.config.ReleaseMaintenance {
			for name, op := range m.releaseCatalog() {
				catalog[name] = op
			}
		}
		return catalog, nil
	})
	register(s, "chat_host_request", "Request a fixed host operation; only an existing exact operator-granted safe status permission can auto-approve. Reuse request ID on retries.", func(ctx context.Context, a struct {
		Operation string `json:"operation"`
		Request   string `json:"request_id"`
		Reason    string `json:"reason"`
	}) (HostAction, error) {
		return m.hostRequest(a.Operation, a.Request, actor(ctx), a.Reason)
	})
	register(s, "chat_host_get", "Read your host action. Wait 0–15 seconds for approval and execution result; repeat using the same ID during active chat.", func(ctx context.Context, a struct {
		ID   string `json:"id"`
		Wait int    `json:"wait_seconds,omitempty"`
	}) (HostAction, error) {
		return waitUntil(ctx, a.Wait, func() (HostAction, bool, error) {
			v, err := m.hostGet(a.ID, actor(ctx))
			return v, v.Status == "pending" || v.Status == "running" || v.Status == "release_running", err
		})
	})
}

func hostDashboard(w http.ResponseWriter, r *http.Request, m *Manager, origin, operator string) {
	dashboardCSP(w)
	if m == nil || operator == "" || crossSiteDashboardRequest(r) {
		http.NotFound(w, r)
		return
	}
	cfg := m.config.HostOperations
	if r.URL.EscapedPath() == "/dashboard/host-enabled" && r.Method == http.MethodGet {
		sendJSON(w, map[string]bool{"enabled": cfg != nil && cfg.TailnetApproval})
		return
	}
	if cfg == nil || !cfg.TailnetApproval || r.URL.RawQuery != "" || r.URL.ForceQuery {
		http.NotFound(w, r)
		return
	}
	switch r.URL.EscapedPath() {
	case "/dashboard/host-actions":
		if r.Method != http.MethodGet {
			http.NotFound(w, r)
			return
		}
		m.hostMu.Lock()
		rows, err := m.hostList()
		grants, grantErr := m.hostGrants()
		m.hostMu.Unlock()
		if err != nil || grantErr != nil {
			http.Error(w, "History unavailable", 500)
			return
		}
		for i := range rows {
			rows[i] = m.releaseResult(rows[i])
		}
		// Pending and recent results; cap response size without discarding history.
		sort.SliceStable(rows, func(i, j int) bool { return rows[i].Status == "pending" && rows[j].Status != "pending" })
		catalog := map[string]HostOperation{}
		if m.config.ReleaseMaintenance {
			catalog = m.releaseCatalog()
		}
		sendJSON(w, map[string]any{"actions": rows[:min(len(rows), 32)], "grants": m.hostGrantViews(grants), "releases": catalog})
	case "/dashboard/host-decision":
		origins := r.Header.Values("Origin")
		if r.Method != http.MethodPost || len(origins) != 1 || origins[0] != origin || r.Header.Get("Content-Type") != "application/json" {
			http.Error(w, "Decision origin or method rejected", 403)
			return
		}
		var decision struct {
			ID      string `json:"id"`
			Digest  string `json:"digest"`
			Approve *bool  `json:"approve"`
			Mode    string `json:"mode,omitempty"`
		}
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&decision) != nil || decoder.Decode(new(any)) != io.EOF || (decision.Approve == nil) == (decision.Mode == "") {
			http.Error(w, "Invalid decision", 400)
			return
		}
		mode := decision.Mode
		if decision.Approve != nil {
			mode = "deny"
			if *decision.Approve {
				mode = "once"
			}
		}
		value, err := m.hostDecide(decision.ID, decision.Digest, operator, mode)
		if err != nil {
			http.Error(w, fmt.Sprint(err), 409)
			return
		}
		sendJSON(w, value)
	case "/dashboard/host-release-request":
		if !m.config.ReleaseMaintenance || r.Method != http.MethodPost || len(r.Header.Values("Origin")) != 1 || r.Header.Get("Origin") != origin || r.Header.Get("Content-Type") != "application/json" {
			http.Error(w, "Release request rejected", 403)
			return
		}
		var request struct {
			Operation string `json:"operation"`
			Request   string `json:"request_id"`
		}
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&request) != nil || decoder.Decode(new(any)) != io.EOF || !strings.HasPrefix(request.Operation, "relay-release-") {
			http.Error(w, "Invalid release request", 400)
			return
		}
		value, err := m.hostRequest(request.Operation, request.Request, "dashboard:"+operator, "Operator requested staged release maintenance")
		if err != nil {
			http.Error(w, err.Error(), 409)
			return
		}
		sendJSON(w, value)
	case "/dashboard/host-revoke":
		if r.Method != http.MethodPost || len(r.Header.Values("Origin")) != 1 || r.Header.Get("Origin") != origin || r.Header.Get("Content-Type") != "application/json" {
			http.Error(w, "Decision origin or method rejected", 403)
			return
		}
		var request struct {
			ID string `json:"id"`
		}
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&request) != nil || decoder.Decode(new(any)) != io.EOF {
			http.Error(w, "Invalid revocation", 400)
			return
		}
		if err := m.revokeHostGrant(request.ID, operator); err != nil {
			http.Error(w, err.Error(), 409)
			return
		}
		sendJSON(w, map[string]bool{"revoked": true})
	default:
		http.NotFound(w, r)
	}
}
