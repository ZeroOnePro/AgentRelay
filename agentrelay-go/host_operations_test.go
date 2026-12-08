package main

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestHostOperationPolicy(t *testing.T) {
	dir := t.TempDir()
	work, state, cwd := filepath.Join(dir, "work"), filepath.Join(dir, "state"), filepath.Join(dir, "trusted")
	for _, p := range []string{work, state, cwd} {
		if err := os.Mkdir(p, 0700); err != nil {
			t.Fatal(err)
		}
	}
	cfg := Config{Workspace: work, State: state, Workers: 1, TailnetDashboard: &TailnetDashboardConfig{Port: 8773, Host: "relay.example.ts.net", UserLogin: "owner@example.invalid"}, HostOperations: &HostOperationsConfig{TailnetApproval: true, Operations: map[string]HostOperation{"status": {Argv: []string{"/usr/bin/printf", "ok"}, Cwd: cwd, Timeout: 5}}}}
	if _, err := validateLayout(cfg); err != nil {
		t.Fatal(err)
	}
	withoutTailnet := cfg
	withoutTailnet.TailnetDashboard = nil
	if _, err := validateLayout(withoutTailnet); err == nil {
		t.Fatal("approval without private dashboard accepted")
	}
	op := cfg.HostOperations.Operations["status"]
	op.Cwd = work
	cfg.HostOperations.Operations["status"] = op
	if _, err := validateLayout(cfg); err == nil {
		t.Fatal("managed cwd accepted")
	}
	op.Cwd = cwd
	cfg.HostOperations.Operations["status"] = op
	var b hostOutput
	payload := bytes.Repeat([]byte("x"), 64<<10)
	if n, err := b.Write(payload); err != nil || n != len(payload) || b.buffer.Len() != 32<<10 || !b.truncated {
		t.Fatal("host output cap failed")
	}
}

func TestHostDashboardSeparateIdentity(t *testing.T) {
	dir := t.TempDir()
	cfg := Config{Workspace: filepath.Join(dir, "work"), State: filepath.Join(dir, "state"), Workers: 1}
	m, err := openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	defer m.Close()
	// Default disabled even on the authenticated private Tailscale route.
	tail := TailnetDashboardConfig{Host: "relay.example.ts.net", UserLogin: "owner@example.invalid"}
	h := tailnetDashboardGateway(m, tail)
	req := httptest.NewRequest(http.MethodGet, "https://"+tail.Host+"/dashboard/host-enabled", nil)
	req.RemoteAddr = "127.0.0.1:19000"
	req.Header.Set("Tailscale-User-Login", tail.UserLogin)
	req.Header.Set("X-Forwarded-Proto", "https")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "\"enabled\":false") {
		t.Fatalf("default approval state: %d %s", rec.Code, rec.Body.String())
	}
}

func TestAlwaysAllowPolicy(t *testing.T) {
	op := HostOperation{Argv: []string{"/usr/bin/systemctl", "--user", "is-active", "agentrelay.service"}, Cwd: "/tmp", Timeout: 15, AllowAlways: true}
	if !op.alwaysEligible() {
		t.Fatal("fixed status rejected")
	}
	for _, args := range [][]string{{"/usr/bin/systemctl", "--user", "restart", "agentrelay.service"}, {"/usr/bin/bash", "-c", "true"}, {"/usr/bin/systemctl", "--user", "is-active", "other.service"}, {"/usr/bin/systemctl", "--user", "is-active", "--all"}, {"/usr/bin/systemctl", "--user", "is-active", "agentrelay.service", "agentrelay.service"}} {
		invalid := op
		invalid.Argv = args
		if invalid.alwaysEligible() {
			t.Fatalf("unsafe always allow: %v", args)
		}
	}
	disabled := op
	disabled.AllowAlways = false
	if disabled.alwaysEligible() {
		t.Fatal("opt-in bypassed")
	}
	dir := t.TempDir()
	work, state, cwd := filepath.Join(dir, "work"), filepath.Join(dir, "state"), filepath.Join(dir, "trusted")
	if err := os.Mkdir(cwd, 0700); err != nil {
		t.Fatal(err)
	}
	op.Cwd = cwd
	cfg := Config{Workspace: work, State: state, Workers: 1, TailnetDashboard: &TailnetDashboardConfig{Port: 8773, Host: "relay.example.ts.net", UserLogin: "owner@example.invalid"}, HostOperations: &HostOperationsConfig{TailnetApproval: true, Operations: map[string]HostOperation{"status": op}}}
	m, err := openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	a := HostAction{HostOperation: op, Operation: "status", Client: "e2e"}
	operator := "tailnet:" + cfg.TailnetDashboard.UserLogin
	if err := m.saveHostGrant(a, "peer"); err == nil {
		t.Fatal("nonoperator grant")
	}
	if err := m.saveHostGrant(a, operator); err != nil {
		t.Fatal(err)
	}
	if err := m.saveHostGrant(a, operator); err != nil {
		t.Fatal(err)
	}
	grants, err := m.hostGrants()
	if err != nil || len(grants) != 1 {
		t.Fatalf("grants: %+v %v", grants, err)
	}
	m.Close()
	m, err = openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	defer m.Close()
	grants, err = m.hostGrants()
	if err != nil || len(grants) != 1 {
		t.Fatalf("persisted grants: %+v %v", grants, err)
	}
	if _, ok := m.matchHostGrant(a, grants); !ok {
		t.Fatal("grant lost on restart")
	}
	peer := a
	peer.Client = "peer"
	if _, ok := m.matchHostGrant(peer, grants); ok {
		t.Fatal("cross identity grant")
	}
	changed := op
	changed.Timeout = 16
	cfg.HostOperations.Operations["status"] = changed
	if _, ok := m.matchHostGrant(a, grants); ok {
		t.Fatal("changed definition accepted")
	}
	cfg.HostOperations.Operations["status"] = op
	if err := m.revokeHostGrant(grants[0].ID, "peer"); err == nil {
		t.Fatal("nonoperator revocation")
	}
	if err := m.revokeHostGrant(grants[0].ID, operator); err != nil {
		t.Fatal(err)
	}
	grants, err = m.hostGrants()
	if err != nil || len(grants) != 0 {
		t.Fatalf("revoked grant: %+v %v", grants, err)
	}
}
