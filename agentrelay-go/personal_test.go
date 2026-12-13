package main

import (
	"context"
	"encoding/json"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestPersonalIsolation(t *testing.T) {
	cfg := Config{Personal: true, Auth: AuthConfig{Mode: "bearer", Tokens: map[string]string{"chatgpt-tunnel": newID() + newID()}}}
	if err := cfg.validatePersonal(); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []func(*Config){
		func(c *Config) { c.Auth.PublicURL = "https://example.invalid/mcp" },
		func(c *Config) { c.Auth.Tokens = map[string]string{"other": newID() + newID()} },
		func(c *Config) {
			c.Auth.Tokens = map[string]string{"chatgpt-tunnel": newID() + newID(), "peer": newID() + newID()}
		},
		func(c *Config) { c.LocalDashboardPort = 8772 },
		func(c *Config) { c.Auth.Mode = "oauth" },
		func(c *Config) { c.ReadOnly = []string{"shared"} },
	} {
		c := cfg
		bad(&c)
		if c.validatePersonal() == nil {
			t.Fatal("unsafe personal config accepted")
		}
	}
	r := httptest.NewRequest("POST", "http://127.0.0.1:18900/mcp", nil)
	r.Header.Set("X-Forwarded-Client-Cert", "unused")
	if !personalRequest(r) {
		t.Fatal("local request rejected")
	}
	for _, h := range []string{"Origin", "Forwarded", "X-Forwarded-For", "Sec-Fetch-Site"} {
		r.Header.Set(h, "external")
		if personalRequest(r) {
			t.Fatal(h)
		}
		r.Header.Del(h)
	}
}

func TestPersonalWSL(t *testing.T) {
	binary := os.Getenv("AGENTRELAY_E2E_BINARY")
	if binary == "" {
		t.Skip("WSL integration")
	}
	base := t.TempDir()
	if err := os.Mkdir(filepath.Join(base, "work"), 0700); err != nil {
		t.Fatal(err)
	}
	token := newID() + newID()
	cfg := Config{Personal: true, Workspace: filepath.Join(base, "work"), State: filepath.Join(base, "state"), Auth: AuthConfig{Mode: "bearer", Tokens: map[string]string{"chatgpt-tunnel": token}}}
	data, err := json.Marshal(cfg)
	if err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(base, "config.json")
	if err = os.WriteFile(file, data, 0600); err != nil {
		t.Fatal(err)
	}
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	port := strconv.Itoa(ln.Addr().(*net.TCPAddr).Port)
	ln.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, binary, "--config", file, "--port", port, "--mcp-only")
	cmd.Stderr = os.Stderr
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { cmd.Process.Signal(os.Interrupt); cmd.Wait() }()
	endpoint := "http://" + addr + "/mcp"
	for i := 0; i < 80; i++ {
		resp, e := http.Post(endpoint, "application/json", nil)
		if e == nil {
			resp.Body.Close()
			if resp.StatusCode != 401 {
				t.Fatal(resp.StatusCode)
			}
			break
		}
		time.Sleep(30 * time.Millisecond)
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "local test", Version: "1"}, nil)
	session, err := client.Connect(ctx, &mcp.StreamableClientTransport{Endpoint: endpoint, DisableStandaloneSSE: true, MaxRetries: -1, HTTPClient: &http.Client{Transport: authenticatedTransport(token), Timeout: 20 * time.Second}}, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer session.Close()
	r := relayTest{t: t, ctx: ctx, session: session}
	var status WorkspaceStatus
	r.call("chat_create", map[string]any{"project": "app"}, &status, false)
	if status.Profile != "personal" {
		t.Fatal(status.Profile)
	}
	verify := func(j Job) {
		var page JobPage
		r.call("chat_job", map[string]any{"project": "app", "job_id": j.ID, "wait_seconds": 15}, &page, false)
		if page.Client != "chatgpt-tunnel" || page.Status != "succeeded" || page.ExitCode == nil || *page.ExitCode != 0 || !strings.Contains(page.Log, "OK") {
			t.Fatalf("%s: %s %s", j.RequestID, page.Status, page.Log)
		}
		t.Log(j.RequestID, page.Status)
	}
	httpFixture := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.Write([]byte("OK")) }))
	defer httpFixture.Close()
	verify(r.command("app", "local-network", "curl", "-fsS", httpFixture.URL))
	verify(r.command("app", "user-files", "sh", "-ec", `test "$(id -u)" != 0; test -d "$HOME"; printf OK > "$1"; cat "$1"`, "test", filepath.Join(base, "output")))
	var j Job
	r.call("chat_pipeline", map[string]any{"project": "app", "request_id": "pipe", "commands": [][]string{{"true"}, {"printf", "OK"}}}, &j, false)
	verify(j)
	r.call("chat_terminal_open", map[string]any{"project": "app", "request_id": "pty", "argv": []string{"sh", "-ec", "test -t 0; echo OK"}}, &j, false)
	verify(j)
	if os.Getenv("AGENTRELAY_INTEROP_TEST") == "1" {
		verify(r.command("app", "interop", "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Write-Output OK"))
	}
}

func TestPersonalProjects(t *testing.T) {
	root := t.TempDir()
	if err := os.Chmod(root, 0700); err != nil {
		t.Fatal(err)
	}
	if err := personalRoot(root); err != nil {
		t.Fatal(err)
	}
	cfg := Config{Workspace: root, Personal: true, PersonalProjects: map[string]string{"sample": "Sample"}, Auth: AuthConfig{Mode: "bearer", Tokens: map[string]string{"chatgpt-tunnel": newID() + newID(), "claude-local": newID() + newID()}}}
	if err := cfg.validatePersonal(); err != nil {
		t.Fatal(err)
	}
	m := Manager{config: cfg}
	if m.projectPaths("sample").work != filepath.Join(root, "Sample") {
		t.Fatal("wrong project")
	}
	cfg.PersonalProjects["sample"] = "../sample"
	if cfg.validatePersonal() == nil {
		t.Fatal("accepted traversal")
	}
	cfg.Personal = false
	if cfg.validatePersonal() == nil {
		t.Fatal("accepted public mapping")
	}
}
