package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
	"golang.org/x/sys/unix"
)

type authenticatedTransport string

func (token authenticatedTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	signed := r.Clone(r.Context())
	signed.Header.Set("Authorization", "Bearer "+string(token))
	return http.DefaultTransport.RoundTrip(signed)
}

type relayTest struct {
	t       *testing.T
	ctx     context.Context
	session *mcp.ClientSession
}

func (r *relayTest) call(name string, args map[string]any, out any, expectError bool) {
	r.t.Helper()
	result, err := r.session.CallTool(r.ctx, &mcp.CallToolParams{Name: name, Arguments: args})
	if err != nil {
		r.t.Fatalf("%s transport: %v", name, err)
	}
	if result.IsError != expectError {
		data, _ := json.Marshal(result.Content)
		r.t.Fatalf("%s error=%v: %s", name, result.IsError, data)
	}
	if out != nil {
		data, err := json.Marshal(result.StructuredContent)
		if err != nil || json.Unmarshal(data, out) != nil {
			r.t.Fatalf("%s invalid structured content: %q", name, data)
		}
	}
}

func (r *relayTest) write(path, value string) {
	r.t.Helper()
	r.call("chat_write", map[string]any{"project": "app", "path": path, "text": value, "expected_sha256": "NEW"}, nil, false)
}

func (r *relayTest) command(project, request string, argv ...string) Job {
	r.t.Helper()
	var job Job
	r.call("chat_run", map[string]any{"project": project, "request_id": request, "argv": argv}, &job, false)
	return job
}

func (r *relayTest) require(project string, job Job, status, output string) JobPage {
	r.t.Helper()
	var result JobPage
	r.call("chat_job", map[string]any{"project": project, "job_id": job.ID, "wait_seconds": 15}, &result, false)
	if result.Status != status || !strings.Contains(result.Log, output) || result.Client != "e2e" {
		r.t.Fatalf("%s expected %s and %q, got %+v", job.RequestID, status, output, result)
	}
	r.t.Logf("%s %s id=%s duration=%v", job.RequestID, result.Status, job.ID, result.FinishedAt-result.StartedAt)
	return result
}

func (r *relayTest) running(project, id, marker string) {
	r.t.Helper()
	for i := 0; i < 60; i++ {
		var result JobPage
		r.call("chat_job", map[string]any{"project": project, "job_id": id}, &result, false)
		if strings.Contains(result.Log, marker) {
			return
		}
		if !active(result.Status) {
			r.t.Fatalf("exited before %q: %+v", marker, result)
		}
		time.Sleep(75 * time.Millisecond)
	}
	r.t.Fatalf("missing job log marker %q", marker)
}

func TestWSLMCP(t *testing.T) {
	binary := os.Getenv("AGENTRELAY_E2E_BINARY")
	if binary == "" {
		t.Skip("set AGENTRELAY_E2E_BINARY to a built Go executable on WSL")
	}
	testDir := t.TempDir()
	cfgPath := filepath.Join(testDir, "config.json")
	work, state, source := filepath.Join(testDir, "work"), filepath.Join(testDir, "state"), filepath.Join(testDir, "reviewed")
	if err := os.Mkdir(source, 0700); err != nil {
		t.Fatal(err)
	}
	file := func(path, contents string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(contents), 0600); err != nil {
			t.Fatal(err)
		}
	}
	outside := filepath.Join(testDir, "outside")
	file(outside, "SYNTHETIC-HOST-ONLY")
	file(filepath.Join(source, "README.md"), "reviewed fixture")
	file(filepath.Join(source, "example.py"), "def should_find_symbol():\n    return 1\n")
	file(filepath.Join(source, "example.ts"), "export const shouldFindSymbol = (): number => 1;\n")
	file(filepath.Join(source, "go.mod"), "module local.test/fixture\n\ngo 1.25\n")
	file(filepath.Join(source, "a.go"), "package fixture\n\nfunc Target() int { return 7 }\n")
	callLine := "func Caller() int { return Target() }"
	file(filepath.Join(source, "b.go"), "package fixture\n\n"+callLine+"\n")
	file(filepath.Join(source, ".env.local"), "SYNTHETIC-SKIP")
	if err := os.Symlink(outside, filepath.Join(source, "outside-link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(outside, filepath.Join(source, "outside-hardlink")); err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	listener.Close()
	base := "http://127.0.0.1:" + strconv.Itoa(port)
	token := base64.RawURLEncoding.EncodeToString([]byte(newID() + newID()))
	peerToken := base64.RawURLEncoding.EncodeToString([]byte(newID() + newID()))
	config := Config{Workspace: work, State: state, Sources: map[string]string{"reference": source}, ReadOnly: []string{"reference"},
		Workers: 2, Registry: true, Browser: os.Getenv("AGENTRELAY_E2E_BROWSER"),
		Gopls: os.Getenv("AGENTRELAY_E2E_GOPLS"), GoToolchain: os.Getenv("AGENTRELAY_E2E_GOROOT"),
		Auth: AuthConfig{Mode: "bearer", PublicURL: "https://test-relay.invalid/mcp", Tokens: map[string]string{"e2e": token, "peer": peerToken}}}
	cfg, _ := json.Marshal(config)
	file(cfgPath, string(cfg))
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	var process *exec.Cmd
	start := func() {
		t.Helper()
		logFile, err := os.OpenFile(filepath.Join(testDir, "server.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
		if err != nil {
			t.Fatal(err)
		}
		defer logFile.Close()
		process = exec.Command(binary, "--config", cfgPath, "--port", strconv.Itoa(port))
		process.Stdout, process.Stderr = logFile, logFile
		if err := process.Start(); err != nil {
			t.Fatal(err)
		}
		for i := 0; i < 80; i++ {
			resp, err := http.Get(base + "/dashboard/state")
			if err == nil {
				resp.Body.Close()
				if resp.StatusCode == 401 {
					return
				}
			}
			time.Sleep(50 * time.Millisecond)
		}
		data, _ := os.ReadFile(filepath.Join(testDir, "server.log"))
		t.Fatalf("server startup failed: %s", data)
	}
	t.Cleanup(func() {
		if process != nil && process.ProcessState == nil {
			_ = process.Process.Signal(os.Interrupt)
			_ = process.Wait()
		}
	})
	connect := func(credential string) *relayTest {
		t.Helper()
		client := mcp.NewClient(&mcp.Implementation{Name: "AgentRelay Go E2E", Version: "1"}, nil)
		session, err := client.Connect(ctx, &mcp.StreamableClientTransport{
			Endpoint: base + "/mcp", DisableStandaloneSSE: true, MaxRetries: -1,
			HTTPClient: &http.Client{Transport: authenticatedTransport(credential), Timeout: 20 * time.Second},
		}, nil)
		if err != nil {
			t.Fatal(err)
		}
		return &relayTest{t: t, ctx: ctx, session: session}
	}
	start()
	verifyModernDiscovery(t, base, token)
	req, _ := http.NewRequest(http.MethodPost, base+"/mcp", strings.NewReader("{}"))
	resp, err := http.DefaultClient.Do(req)
	if err != nil || resp.StatusCode != 401 {
		t.Fatalf("unauthenticated MCP was not blocked: %v", err)
	}
	resp.Body.Close()
	req, _ = http.NewRequest(http.MethodPost, base+"/mcp", strings.NewReader("{}"))
	req.Header.Set("Origin", "https://different.invalid")
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err = http.DefaultClient.Do(req)
	if err != nil || resp.StatusCode != 403 {
		t.Fatalf("unexpected Origin was not blocked: %v", err)
	}
	resp.Body.Close()
	init := `{"jsonrpc":"2.0","id":101,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"e2e","version":"1"}}}`
	for host, expected := range map[string]int{"test-relay.invalid": 200, "rebind.invalid": 403} {
		req, _ = http.NewRequest(http.MethodPost, base+"/mcp", strings.NewReader(init))
		req.Host = host
		req.Header.Set("Authorization", "Bearer "+token)
		req.Header.Set("Accept", "application/json, text/event-stream")
		req.Header.Set("Content-Type", "application/json")
		resp, err := http.DefaultClient.Do(req)
		if err != nil || resp.StatusCode != expected {
			t.Fatalf("unexpected tunnel Host %s status: %v, %v", host, resp, err)
		}
		resp.Body.Close()
	}
	r := connect(token)
	defer r.session.Close()
	tools, err := r.session.ListTools(ctx, nil)
	if err != nil || len(tools.Tools) != 19 {
		t.Fatalf("unexpected MCP discovery: %v, %v", tools, err)
	}
	r.call("chat_create", map[string]any{"project": "app"}, nil, false)
	r.call("chat_create", map[string]any{"project": "other"}, nil, false)
	peer := connect(peerToken)
	defer peer.session.Close()
	verifySharedChatWorkspace(t, r, peer)
	r.call("chat_create", map[string]any{"project": "reference", "source": "reference"}, nil, false)
	for _, path := range []string{".env.local", "outside-link", "outside-hardlink", "../app/package.json"} {
		r.call("chat_read", map[string]any{"project": "reference", "path": path}, nil, true)
	}
	r.call("chat_run", map[string]any{"project": "reference", "request_id": "readonly", "argv": []string{"true"}}, nil, true)
	var inspection Job
	r.call("chat_inspect", map[string]any{"project": "reference", "request_id": "inspect"}, &inspection, false)
	cold := r.require("reference", inspection, "succeeded", "README.md")
	assertIndex(t, cold, 4, 0)
	r.call("chat_inspect", map[string]any{"project": "reference", "request_id": "symbols", "symbol": "symbol"}, &inspection, false)
	symbols := r.require("reference", inspection, "succeeded", "should_find_symbol")
	if !strings.Contains(symbols.Log, "shouldFindSymbol") {
		t.Fatalf("missing TypeScript definition: %s", symbols.Log)
	}
	assertIndex(t, symbols, 0, 4)
	verifyIncrementalEdits(t, r)
	verifyGoNavigation(t, r, callLine, config.Gopls != "")
	var metadata map[string]any
	r.call("chat_npm_metadata", map[string]any{"project": "app", "name": "is-number", "version": "7.0.0"}, &metadata, false)
	const integrity = "sha512-41Cifkg6e8TylSpdtTpeLVMqvSBEVzTttHvERD741+pnZ8ANv0004MRL43QKPDlK9cGvNp6NZWZUBlbGXYxxng=="
	if metadata["integrity"] != integrity {
		t.Fatal("unexpected is-number checksum")
	}
	dependencies := map[string]string{"is-number": "7.0.0"}
	packages := map[string]any{"": map[string]any{"name": "fixture", "version": "1.0.0", "dependencies": dependencies},
		"node_modules/is-number": map[string]any{"version": "7.0.0", "resolved": metadata["resolved"], "integrity": integrity}}
	if config.Browser != "" {
		var browser map[string]any
		r.call("chat_npm_metadata", map[string]any{"project": "app", "name": "playwright-core", "version": "1.58.2"}, &browser, false)
		dependencies["playwright-core"] = "1.58.2"
		packages["node_modules/playwright-core"] = map[string]any{
			"version": browser["version"], "resolved": browser["resolved"], "integrity": browser["integrity"]}
	}
	manifest, _ := json.Marshal(map[string]any{"name": "fixture", "version": "1.0.0", "dependencies": dependencies,
		"scripts": map[string]string{"test": "node --test src/value.test.cjs"}})
	lock, _ := json.Marshal(map[string]any{"name": "fixture", "version": "1.0.0", "lockfileVersion": 3, "packages": packages})
	r.write("package.json", string(manifest))
	r.write("package-lock.json", string(lock))
	var install Job
	r.call("chat_install_npm", map[string]any{"project": "app", "request_id": "install"}, &install, false)
	script := `test ! -e "$1"; test ! -e ../app; test ! -e /mnt/c; test ! -e /etc/sudoers;
		if timeout 2 bash -c 'echo > /dev/tcp/127.0.0.1/"$1"' bash "$2" 2>/dev/null; then exit 9; fi; echo boundaries`
	probe := r.command("other", "isolation", "bash", "-ec", script, "bash", outside, strconv.Itoa(port))
	r.require("other", probe, "succeeded", "boundaries")
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	testExecutable, err := os.ReadFile(self)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(work, "other", "boundary-probe"), testExecutable, 0700); err != nil {
		t.Fatal(err)
	}
	seccomp := r.command("other", "socket-boundary", "env", "AGENTRELAY_PROBE_SOCKET=1",
		"./boundary-probe", "-test.run=^TestSandboxSocketBoundary$", "-test.v")
	r.require("other", seccomp, "succeeded", "socket policy")
	r.require("app", install, "succeeded", "Verified registry tarballs")
	r.require("app", r.command("app", "init", "bash", "-ec", "git init -q; mkdir src; printf 'node_modules/\n' > .gitignore"),
		"succeeded", "")
	bad := "module.exports = value => !require('is-number')(value);\n"
	good := strings.Replace(bad, "=> !", "=> ", 1)
	r.write("src/value.cjs", bad)
	r.write("src/value.test.cjs", `const test=require('node:test'), assert=require('node:assert/strict');
test('numeric strings',()=>assert.equal(require('./value.cjs')('2'), true));`+"\n")
	failed := r.require("app", r.command("app", "fail", "npm", "test"), "failed", "false !== true")
	if failed.ExitCode == nil || *failed.ExitCode == 0 || failed.Diagnostics.Counts["fail"] != 1 {
		t.Fatalf("missing structured failure: %+v", failed)
	}
	var original FileResult
	r.call("chat_read", map[string]any{"project": "app", "path": "src/value.cjs"}, &original, false)
	if original.Text == nil || *original.Text != bad {
		t.Fatal("unexpected original file")
	}
	patch := "--- a/src/value.cjs\n+++ b/src/value.cjs\n@@ -1 +1 @@\n-" + bad + "+" + good
	var fixed Job
	r.call("chat_patch", map[string]any{"project": "app", "request_id": "fix", "patch": patch}, &fixed, false)
	r.require("app", fixed, "succeeded", "")
	var retest Job
	r.call("chat_pipeline", map[string]any{"project": "app", "request_id": "retest",
		"commands": [][]string{{"node", "--check", "src/value.cjs"}, {"npm", "test"}}}, &retest, false)
	passed := r.require("app", retest, "succeeded", "# pass 1")
	if config.Browser != "" {
		r.write("src/browser.cjs", browserFixture)
		r.require("app", r.command("app", "browser", "env", "BROWSER=/browser/"+filepath.Base(config.Browser),
			"node", "--test", "src/browser.cjs"), "succeeded", "browser fixture")
	}
	git := r.require("app", r.command("app", "commit", "bash", "-ec",
		"git add . && git commit -qm 'Validate numeric strings' && git diff --exit-code && git rev-parse HEAD"), "succeeded", "")
	commit := strings.TrimSpace(git.Log)
	if len(commit) != 40 {
		t.Fatalf("invalid Git commit evidence: %q", git.Log)
	}
	t.Logf("synthetic project commit %s", commit)
	var tty Job
	r.call("chat_terminal_open", map[string]any{"project": "app", "request_id": "pty", "argv": []string{
		"bash", "-ec", `test -t 0; echo 'PTY READY'; IFS= read -r line; printf 'received=%s\n' "$line"; stty size < /dev/tty`,
	}}, &tty, false)
	parallel := r.command("other", "parallel", "bash", "-ec", "echo PEER READY; sleep 4")
	r.running("app", tty.ID, "PTY READY")
	r.running("other", parallel.ID, "PEER READY")
	pointers := []jobPointer{{Project: "app", JobID: tty.ID}, {Project: "other", JobID: parallel.ID}}
	var overlap batchPage
	r.call("chat_jobs", map[string]any{"jobs": pointers}, &overlap, false)
	if len(overlap.Pending) != 2 || overlap.Jobs[0].Status != "running" || overlap.Jobs[1].Status != "running" {
		t.Fatalf("jobs did not overlap: %+v", overlap)
	}
	r.call("chat_run", map[string]any{"project": "app", "request_id": "overlap", "argv": []string{"true"}}, nil, true)
	r.call("chat_terminal_resize", map[string]any{"project": "app", "job_id": tty.ID, "rows": 32, "columns": 120}, nil, false)
	var sent map[string]any
	r.call("chat_terminal_input", map[string]any{"project": "app", "job_id": tty.ID, "text": "hello\n"}, &sent, false)
	if sent["bytes_written"] != float64(6) {
		t.Fatalf("incomplete PTY input: %+v", sent)
	}
	page := r.require("app", tty, "succeeded", "received=hello")
	if !strings.Contains(page.Log, "32 120") {
		t.Fatalf("PTY did not resize: %q", page.Log)
	}
	r.call("chat_jobs", map[string]any{"jobs": pointers, "wait_seconds": 10}, &overlap, false)
	if len(overlap.Pending) != 0 || overlap.Jobs[1].Status != "succeeded" {
		t.Fatal("concurrent job did not complete")
	}
	child := r.command("app", "cancel", "bash", "-ec", "sleep 300 & echo CHILD READY; wait")
	r.running("app", child.ID, "CHILD READY")
	r.call("chat_cancel", map[string]any{"project": "app", "job_id": child.ID}, nil, false)
	r.require("app", child, "cancelled", "")
	if !scopeGone(child.ID) {
		t.Fatal("cancel left a live cgroup")
	}
	big := r.require("app", r.command("app", "log-bound", "head", "-c", "800000", "/dev/zero"), "log_limit", "")
	info, err := os.Stat(filepath.Join(state, "app", big.ID+".log"))
	if err != nil || info.Size() != maxLog {
		t.Fatalf("unexpected log size: %v, %v", info, err)
	}
	logText := strings.Repeat("x", dashboardLogPageSize-1) + "🚀 <em>literal output</em>\n"
	logCommand := "process.stdout.write('x'.repeat(16383) + '🚀 <em>literal output</em>\\n')"
	logJob := r.command("app", "dashboard-log-page", "node", "-e", logCommand)
	r.require("app", logJob, "succeeded", "xxxxxxxx")
	verifyDashboardLog(t, base, token, logJob, logText)
	if err := os.Link(outside, filepath.Join(work, "other", "linked")); err != nil {
		t.Fatal(err)
	}
	blocked := r.command("other", "linked-blocked", "true")
	r.require("other", blocked, "failed", "hardlink outside")
	checkpoint := fmt.Sprintf("Passed %s and committed %s", passed.ID, commit)
	r.call("chat_checkpoint", map[string]any{"project": "app", "text": checkpoint, "expected_revision": 0}, nil, false)
	crash := r.command("app", "crash", "bash", "-ec", "echo CRASH READY; sleep 300")
	r.running("app", crash.ID, "CRASH READY")
	r.session.Close()
	if err := process.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = process.Wait()
	start()
	recovered := connect(token)
	defer recovered.session.Close()
	recovered.require("app", crash, "interrupted", "CRASH READY")
	var workspace WorkspaceStatus
	recovered.call("chat_workspace", map[string]any{"project": "app"}, &workspace, false)
	if workspace.Context.Text != checkpoint || workspace.Context.Revision != 1 || !scopeGone(crash.ID) {
		t.Fatalf("restart did not recover state: %+v", workspace.Context)
	}
	recovered.require("app", recovered.command("app", "post-restart", "git", "rev-parse", "HEAD"), "succeeded", commit)
	recovered.call("chat_inspect", map[string]any{"project": "reference", "request_id": "recovered-index", "symbol": "Target"}, &inspection, false)
	assertIndex(t, recovered.require("reference", inspection, "succeeded", "Target"), 0, 4)
}

func verifySharedChatWorkspace(t *testing.T, first, peer *relayTest) {
	t.Helper()
	const project = "handoff"
	first.call("chat_create", map[string]any{"project": project}, nil, false)
	var before FileResult
	first.call("chat_write", map[string]any{"project": project, "path": "value.txt", "text": "first\n", "expected_sha256": "NEW"}, &before, false)
	first.call("chat_checkpoint", map[string]any{"project": project, "text": "resume shared work", "expected_revision": 0}, nil, false)
	var resumed WorkspaceStatus
	peer.call("chat_workspace", map[string]any{"project": project}, &resumed, false)
	if resumed.Context.Revision != 1 || resumed.Context.Text != "resume shared work" {
		t.Fatalf("peer did not recover shared context: %+v", resumed.Context)
	}
	var original FileResult
	peer.call("chat_read", map[string]any{"project": project, "path": "value.txt"}, &original, false)
	if original.Text == nil || *original.Text != "first\n" || original.SHA != before.SHA {
		t.Fatal("peer did not read the same file")
	}
	peer.call("chat_write", map[string]any{"project": project, "path": "value.txt", "text": "peer\n", "expected_sha256": original.SHA}, nil, false)
	first.call("chat_write", map[string]any{"project": project, "path": "value.txt", "text": "stale\n", "expected_sha256": before.SHA}, nil, true)
	peer.call("chat_checkpoint", map[string]any{"project": project, "text": "peer verified", "expected_revision": 1}, nil, false)
	first.call("chat_checkpoint", map[string]any{"project": project, "text": "stale", "expected_revision": 1}, nil, true)
	var terminal Job
	first.call("chat_terminal_open", map[string]any{"project": project, "request_id": "handoff-pty", "argv": []string{"bash", "-ec", `echo READY; IFS= read -r line; printf 'received=%s\n' "$line"; cat value.txt`}}, &terminal, false)
	peer.running(project, terminal.ID, "READY")
	peer.call("chat_run", map[string]any{"project": project, "request_id": "busy-peer", "argv": []string{"true"}}, nil, true)
	peer.call("chat_terminal_input", map[string]any{"project": project, "job_id": terminal.ID, "text": "handoff\n"}, nil, false)
	var result JobPage
	peer.call("chat_job", map[string]any{"project": project, "job_id": terminal.ID, "wait_seconds": 15}, &result, false)
	if result.Status != "succeeded" || result.ExitCode == nil || *result.ExitCode != 0 || result.Client != "e2e" || !strings.Contains(result.Log, "received=handoff") || !strings.Contains(result.Log, "peer") {
		t.Fatalf("peer terminal handoff failed: %+v", result)
	}
	job := peer.command(project, "peer-command", "cat", "value.txt")
	first.call("chat_job", map[string]any{"project": project, "job_id": job.ID, "wait_seconds": 15}, &result, false)
	if result.Status != "succeeded" || result.Client != "peer" || !strings.Contains(result.Log, "peer") {
		t.Fatalf("peer identity or output lost: %+v", result)
	}
	first.call("chat_workspace", map[string]any{"project": project}, &resumed, false)
	if resumed.Context.Revision != 2 || resumed.Context.Text != "peer verified" {
		t.Fatal("first client did not recover the peer checkpoint")
	}
}

func verifyDashboardLog(t *testing.T, base, token string, job Job, expected string) {
	t.Helper()
	read := func(project, offset, host string, authorized bool, status int) dashboardLogPage {
		t.Helper()
		path := base + "/dashboard/job?project=" + project + "&id=" + job.ID + "&offset=" + offset
		req, err := http.NewRequest(http.MethodGet, path, nil)
		if err != nil {
			t.Fatal(err)
		}
		if authorized {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		if host != "" {
			req.Host = host
		}
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != status {
			t.Fatalf("dashboard job page: got HTTP %d, want %d", resp.StatusCode, status)
		}
		var page dashboardLogPage
		if status == http.StatusOK {
			if err := json.NewDecoder(resp.Body).Decode(&page); err != nil {
				t.Fatal(err)
			}
		}
		return page
	}
	read("app", "0", "", false, http.StatusUnauthorized)
	read("app", "0", "test-relay.invalid", true, http.StatusNotFound)
	read("other", "0", "", true, http.StatusNotFound)
	read("app", "-1", "", true, http.StatusBadRequest)
	first := read("app", "0", "", true, http.StatusOK)
	second := read("app", strconv.FormatInt(first.NextOffset, 10), "", true, http.StatusOK)
	if first.ID != job.ID || first.Client != "e2e" || first.Status != "succeeded" || !first.HasMore ||
		first.NextOffset != dashboardLogPageSize || second.HasMore || second.NextOffset != int64(len(expected)) {
		t.Fatal("unexpected dashboard job metadata or log offsets")
	}
	if string(first.Chunk)+string(second.Chunk) != expected {
		t.Fatal("dashboard log bytes were not preserved across pages")
	}
}

func verifyModernDiscovery(t *testing.T, base, token string) {
	t.Helper()
	const protocol = "2026-07-28"
	const metaKey = "io.modelcontextprotocol/"
	params := map[string]any{"_meta": map[string]any{
		metaKey + "protocolVersion":    protocol,
		metaKey + "clientInfo":         map[string]string{"name": "discovery-check", "version": "1"},
		metaKey + "clientCapabilities": map[string]any{},
	}}
	post := func(method, name string, authorized bool, status int, result any) {
		t.Helper()
		data, err := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
		if err != nil {
			t.Fatal(err)
		}
		req, err := http.NewRequest(http.MethodPost, base+"/mcp", strings.NewReader(string(data)))
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		req.Header.Set("Mcp-Protocol-Version", protocol)
		req.Header.Set("Mcp-Method", method)
		if name != "" {
			req.Header.Set("Mcp-Name", name)
		}
		if authorized {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		res, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		if res.StatusCode != status {
			t.Fatalf("%s: expected HTTP %d, got %d", method, status, res.StatusCode)
		}
		if result != nil {
			payload := struct {
				Result json.RawMessage
				Error  json.RawMessage
			}{}
			if err := json.NewDecoder(res.Body).Decode(&payload); err != nil || len(payload.Error) != 0 ||
				json.Unmarshal(payload.Result, result) != nil {
				t.Fatalf("%s: invalid discovery response: %v %s", method, err, payload.Error)
			}
		}
	}
	post("server/discover", "", false, http.StatusUnauthorized, nil)
	var discovery struct {
		SupportedVersions []string
		Meta              map[string]json.RawMessage `json:"_meta"`
	}
	post("server/discover", "", true, http.StatusOK, &discovery)
	var info struct{ Name, Version string }
	if !slices.Contains(discovery.SupportedVersions, protocol) ||
		json.Unmarshal(discovery.Meta[metaKey+"serverInfo"], &info) != nil || info.Name != "AgentRelay" {
		t.Fatalf("invalid AgentRelay discovery: %+v", discovery)
	}
	var listing struct{ Tools []struct{ Name string } }
	post("tools/list", "", true, http.StatusOK, &listing)
	if len(listing.Tools) != 19 {
		t.Fatalf("new protocol returned %d tools", len(listing.Tools))
	}
	params["name"] = "chat_projects"
	var result struct {
		IsError           bool
		StructuredContent struct{ Projects []string }
	}
	post("tools/call", "chat_projects", true, http.StatusOK, &result)
	if result.IsError || result.StructuredContent.Projects == nil {
		t.Fatal("new protocol tool call did not return a project list")
	}
}

func assertIndex(t *testing.T, page JobPage, parsed, reused int) {
	t.Helper()
	var result struct{ Index indexStats }
	err := json.Unmarshal([]byte(page.Log), &result)
	if err != nil || result.Index != (indexStats{Parsed: parsed, Reused: reused, Persistent: true}) {
		t.Fatalf("want index parsed=%d reused=%d, got %+v: %v", parsed, reused, result.Index, err)
	}
}

func verifyIncrementalEdits(t *testing.T, r *relayTest) {
	t.Helper()
	const original = "def old_name():\n    return 1\n"
	const edited = "def new_name():\n    return 1\n"
	write := func(path, source, expected string) {
		r.call("chat_write", map[string]any{"project": "other", "path": path, "text": source, "expected_sha256": expected}, nil, false)
	}
	inspect := func(request, query, match string) JobPage {
		t.Helper()
		var inspection Job
		r.call("chat_inspect", map[string]any{"project": "other", "request_id": request, "symbol": query}, &inspection, false)
		return r.require("other", inspection, "succeeded", match)
	}
	write("one.py", original, "NEW")
	write("two.py", "def stay():\n    return 2\n", "NEW")
	assertIndex(t, inspect("index-cold", "", "old_name"), 2, 0)
	write("one.py", edited, digest([]byte(original)))
	warm := inspect("index-edited", "", "new_name")
	assertIndex(t, warm, 1, 1)
	if strings.Contains(warm.Log, "old_name") {
		t.Fatal("stale declaration after same-size edit")
	}
	r.require("other", r.command("other", "delete-probe-file", "rm", "one.py"), "succeeded", "")
	removed := inspect("index-deleted", "", "stay")
	assertIndex(t, removed, 0, 1)
	if strings.Contains(removed.Log, "new_name") {
		t.Fatal("deleted file remained indexed")
	}
}

func verifyGoNavigation(t *testing.T, r *relayTest, callLine string, enabled bool) {
	t.Helper()
	var result navigationResult
	query := func(mode, path string, column int) {
		t.Helper()
		var job Job
		r.call("chat_code_navigation", map[string]any{"project": "reference", "request_id": "nav-" + mode,
			"mode": mode, "path": path, "line": 3, "column": column}, &job, !enabled)
		if enabled {
			page := r.require("reference", job, "succeeded", "gopls")
			if err := json.Unmarshal([]byte(page.Log), &result); err != nil {
				t.Fatal(err)
			}
		}
	}
	query("definition", "b.go", strings.Index(callLine, "Target")+1)
	if !enabled {
		return
	}
	if len(result.Locations) != 1 || result.Locations[0].Path != "a.go" || result.Locations[0].Line != 3 {
		t.Fatalf("unexpected definition: %+v", result)
	}
	query("references", "a.go", 6)
	if len(result.Locations) != 2 {
		t.Fatalf("expected declaration and caller locations: %+v", result)
	}
	query("incoming_calls", "a.go", 6)
	if len(result.Calls) != 1 || result.Calls[0].Name != "Caller" ||
		len(result.Calls[0].Sites) == 0 || result.Calls[0].Sites[0].Path != "b.go" {
		t.Fatalf("unexpected incoming calls: %+v", result)
	}
	query("outgoing_calls", "b.go", 6)
	if len(result.Calls) != 1 || result.Calls[0].Name != "Target" || result.Calls[0].Symbol.Path != "a.go" {
		t.Fatalf("unexpected outgoing calls: %+v", result)
	}
	r.call("chat_code_navigation", map[string]any{"project": "reference", "request_id": "nav-outside",
		"mode": "references", "path": "../outside.go", "line": 3, "column": 6}, nil, true)
}

func TestSandboxSocketBoundary(t *testing.T) {
	if os.Getenv("AGENTRELAY_PROBE_SOCKET") != "1" {
		t.Skip("invoked inside the WSL integration sandbox")
	}
	for _, family := range []int{unix.AF_INET, unix.AF_INET6, unix.AF_UNIX} {
		fd, err := unix.Socket(family, unix.SOCK_STREAM, 0)
		if err != nil {
			t.Fatalf("workspace socket family %d: %v", family, err)
		}
		unix.Close(fd)
	}
	fd, err := unix.Socket(unix.AF_VSOCK, unix.SOCK_STREAM, 0)
	if err != unix.EPERM {
		if err == nil {
			unix.Close(fd)
		}
		t.Fatalf("host socket must return EPERM: %v", err)
	}
	t.Log("socket policy verified inside the WSL sandbox")
}

const browserFixture = `
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { chromium } = require('playwright-core');
test('browser fixture', async () => {
  const server = http.createServer((_req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><main><h1>AgentRelay fixture</h1></main>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.BROWSER, chromiumSandbox: false, timeout: 8000,
                                      args: ['--disable-dev-shm-usage'] });
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:' + server.address().port, { timeout: 3000 });
    assert.equal(await page.locator('h1').textContent({ timeout: 3000 }), 'AgentRelay fixture');
  } finally {
    if (browser) await browser.close();
    server.close();
  }
});
`
