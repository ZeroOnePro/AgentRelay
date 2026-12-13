package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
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
	dashboardListener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		listener.Close()
		t.Fatal(err)
	}
	dashboardPort := dashboardListener.Addr().(*net.TCPAddr).Port
	dashboardListener.Close()
	tailListener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		listener.Close()
		t.Fatal(err)
	}
	tailPort := tailListener.Addr().(*net.TCPAddr).Port
	tailListener.Close()
	listener.Close()
	base := "http://127.0.0.1:" + strconv.Itoa(port)
	localDashboard := "http://127.0.0.1:" + strconv.Itoa(dashboardPort)
	token := base64.RawURLEncoding.EncodeToString([]byte(newID() + newID()))
	peerToken := base64.RawURLEncoding.EncodeToString([]byte(newID() + newID()))
	tailConfig := TailnetDashboardConfig{Port: tailPort, Host: "relay.fixture.ts.net", UserLogin: "owner@example.invalid"}
	config := Config{TailnetDashboard: &tailConfig, HostOperations: &HostOperationsConfig{TailnetApproval: true, Operations: map[string]HostOperation{"fixture-status": {Argv: []string{"/usr/bin/printf", "HOST_APPROVED_OK"}, Cwd: source, Timeout: 10}, "relay-status": {Argv: []string{"/usr/bin/systemctl", "--user", "is-active", "agentrelay.service"}, Cwd: source, Timeout: 15, AllowAlways: true}}}, Workspace: work, State: state, Sources: map[string]string{"reference": source}, ReadOnly: []string{"reference"},
		Workers: 2, Registry: true, Browser: os.Getenv("AGENTRELAY_E2E_BROWSER"), LocalDashboardPort: dashboardPort,
		Gopls: os.Getenv("AGENTRELAY_E2E_GOPLS"), GoToolchain: os.Getenv("AGENTRELAY_E2E_GOROOT"),
		GoBuildToolchain: os.Getenv("AGENTRELAY_E2E_BUILD_GOROOT"),
		BuildRuntimes:    BuildRuntimes{Node: os.Getenv("AGENTRELAY_E2E_NODE"), Rust: os.Getenv("AGENTRELAY_E2E_RUST"), Java: os.Getenv("AGENTRELAY_E2E_JAVA")},
		Auth:             AuthConfig{Mode: "bearer", PublicURL: "https://test-relay.invalid/mcp", Tokens: map[string]string{"e2e": token, "peer": peerToken}}}
	config.ArtifactRoot = t.TempDir()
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
				if resp.StatusCode == http.StatusUnauthorized {
					dash, err := http.Get(localDashboard + "/dashboard/state")
					if err == nil {
						dash.Body.Close()
						if dash.StatusCode == http.StatusOK {
							return
						}
					}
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
	peer := connect(peerToken)
	defer peer.session.Close()
	tools, err := r.session.ListTools(ctx, nil)
	if err != nil || len(tools.Tools) != 24 {
		t.Fatalf("unexpected MCP discovery: %v, %v", tools, err)
	}
	r.call("chat_create", map[string]any{"project": "app"}, nil, false)
	r.call("chat_create", map[string]any{"project": "other"}, nil, false)
	r.require("app", r.command("app", "direct-create", "sh", "-ec", "printf sample > demo-1.0.zip"), "succeeded", "")
	r.require("app", r.command("app", "direct-export", "agentrelay-export", "demo-1.0.zip", digest([]byte("sample"))), "succeeded", "Published")
	r.require("app", r.command("app", "direct-verify", "sh", "-ec", "test ! -w /artifacts/demo-1.0.zip; cat /artifacts/demo-1.0.zip; rm demo-1.0.zip"), "succeeded", "sample")
	r.require("other", r.command("other", "direct-isolation", "test", "!", "-e", "/artifacts/demo-1.0.zip"), "succeeded", "")
	verifyCrossIdentityWrites(t, r, peer)
	verifyHostApproval(t, r, peer, base, localDashboard, token, tailConfig)
	verifyHostGrant(t, r, peer, tailConfig)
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
	if config.GoBuildToolchain != "" {
		r.call("chat_write", map[string]any{"project": "other", "path": "main.go", "text": "package main\nfunc main() { println(\"OFFLINE_GO_OK\") }\n", "expected_sha256": "NEW"}, nil, false)
		r.require("other", r.command("other", "go-build-runtime", "bash", "-ec", `test "$(go env GOROOT)" = /go-toolchain; test "$(go env GOTOOLCHAIN)" = local; test "$(go env GOPROXY)" = off; test ! -w /go-toolchain; go build -o /tmp/go-probe main.go; /tmp/go-probe`), "succeeded", "OFFLINE_GO_OK")
	}

	if config.BuildRuntimes.Node != "" {
		r.require("other", r.command("other", "node-runtime", "bash", "-ec", `test "$(command -v node)" = /node-toolchain/bin/node; test "$(command -v npm)" = /node-toolchain/bin/npm; test ! -w /node-toolchain; node -e 'if(+process.versions.node.split(".")[0]<20)process.exit(1);console.log("NODE_RUNTIME_OK")'`), "succeeded", "NODE_RUNTIME_OK")
	}
	if config.BuildRuntimes.Rust != "" {
		r.require("other", r.command("other", "rust-runtime", "bash", "-ec", `test "$(command -v cargo)" = /rust-toolchain/bin/cargo; test "$CARGO_NET_OFFLINE" = true; test ! -w /rust-toolchain; d=$(mktemp -d /work/.rust-probe.XXXXXX); trap 'rm -rf -- "$d"' EXIT; cd "$d"; cargo init --quiet --bin --name relay_probe; printf 'fn main(){println!("RUST_RUNTIME_OK");}' >src/main.rs; cargo run --quiet --offline`), "succeeded", "RUST_RUNTIME_OK")
	}
	if config.BuildRuntimes.Java != "" {
		r.require("other", r.command("other", "java-runtime", "bash", "-ec", `test "$JAVA_HOME" = /java-toolchain; test ! -w /java-toolchain; d=$(mktemp -d /work/.java-probe.XXXXXX); trap 'rm -rf -- "$d"' EXIT; cd "$d"; printf 'class RelayProbe {public static void main(String[] a){System.out.println("JAVA_RUNTIME_OK");}}' >RelayProbe.java; javac RelayProbe.java; java -cp . RelayProbe`), "succeeded", "JAVA_RUNTIME_OK")
	}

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
	passed := r.require("app", retest, "succeeded", "pass 1")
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
	verifyTerminalResume(t, connect(token), r, failed.ID)
	r.write("scratch.txt", "relay scratch\n")
	var deletion Job
	r.call("chat_patch", map[string]any{"project": "app", "request_id": "delete-scratch",
		"patch": "diff --git a/scratch.txt b/scratch.txt\ndeleted file mode 100644\n--- a/scratch.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-relay scratch\n"}, &deletion, false)
	r.require("app", deletion, "succeeded", "")
	r.call("chat_read", map[string]any{"project": "app", "path": "scratch.txt"}, nil, true)
	var tty Job
	r.call("chat_terminal_open", map[string]any{"project": "app", "request_id": "pty", "argv": []string{
		"bash", "-ec", `test -t 0; echo 'PTY READY'; IFS= read -r line; printf 'received=%s\n' "$line"; stty size < /dev/tty`,
	}}, &tty, false)
	parallel := peer.command("other", "parallel", "bash", "-ec", "echo PEER READY; sleep 4")
	peer.running("app", tty.ID, "PTY READY")
	r.running("other", parallel.ID, "PEER READY")
	pointers := []jobPointer{{Project: "app", JobID: tty.ID}, {Project: "other", JobID: parallel.ID}}
	var overlap batchPage
	r.call("chat_jobs", map[string]any{"jobs": pointers}, &overlap, false)
	if len(overlap.Pending) != 2 || overlap.Jobs[0].Status != "running" || overlap.Jobs[1].Status != "running" || overlap.Jobs[1].Client != "peer" {
		t.Fatalf("jobs did not overlap: %+v", overlap)
	}
	peer.call("chat_run", map[string]any{"project": "app", "request_id": "overlap", "argv": []string{"true"}}, nil, true)
	r.call("chat_terminal_resize", map[string]any{"project": "app", "job_id": tty.ID, "rows": 32, "columns": 120}, nil, false)
	var sent map[string]any
	peer.call("chat_terminal_input", map[string]any{"project": "app", "job_id": tty.ID, "request_id": "peer-pty-input", "text": "hello\n"}, &sent, false)
	if sent["bytes_written"] != float64(6) {
		t.Fatalf("incomplete PTY input: %+v", sent)
	}
	// An independently authenticated peer can resume the PTY. The job
	// still belongs to the original caller, checked by require.
	page := peer.require("app", tty, "succeeded", "received=hello")
	if page.ExitCode == nil || *page.ExitCode != 0 {
		t.Fatal("peer handoff exited unsuccessfully")
	}
	if !strings.Contains(page.Log, "32 120") {
		t.Fatalf("PTY did not resize: %q", page.Log)
	}
	r.call("chat_jobs", map[string]any{"jobs": pointers, "wait_seconds": 10}, &overlap, false)
	if len(overlap.Pending) != 0 || overlap.Jobs[1].Status != "succeeded" || overlap.Jobs[1].Client != "peer" {
		t.Fatal("concurrent job did not complete")
	}
	child := r.command("app", "cancel", "bash", "-ec", "sleep 300 & echo CHILD READY; wait")
	var live JobPage
	r.call("chat_job", map[string]any{"project": "app", "job_id": child.ID,
		"wait_seconds": 10, "wait_for_output": true}, &live, false)
	if live.Status != "running" || !strings.Contains(live.Log, "CHILD READY") {
		t.Fatalf("live command output did not return before exit: %+v", live)
	}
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
	var beforeRune, runePage JobPage
	r.call("chat_job", map[string]any{"project": "app", "job_id": logJob.ID, "offset": 16382, "limit": 4}, &beforeRune, false)
	r.call("chat_job", map[string]any{"project": "app", "job_id": logJob.ID, "offset": beforeRune.NextOffset, "limit": 4}, &runePage, false)
	if beforeRune.Log != "x" || beforeRune.NextOffset != 16383 || runePage.Log != "🚀" || runePage.NextOffset != 16387 {
		t.Fatalf("log cursor split a UTF-8 character: %+v %+v", beforeRune, runePage)
	}
	verifyDashboardLog(t, base, token, logJob, logText)
	verifyLocalDashboard(t, localDashboard, logJob, logText)
	if err := os.Link(outside, filepath.Join(work, "other", "linked")); err != nil {
		t.Fatal(err)
	}
	blocked := r.command("other", "linked-blocked", "true")
	r.require("other", blocked, "failed", "hardlink outside")
	checkpoint := fmt.Sprintf("Passed %s and committed %s", passed.ID, commit)
	r.call("chat_checkpoint", map[string]any{"project": "app", "text": checkpoint, "expected_revision": 0}, nil, false)
	var handoff WorkspaceStatus
	peer.call("chat_workspace", map[string]any{"project": "app"}, &handoff, false)
	if handoff.Context.Text != checkpoint || handoff.Context.Revision != 1 {
		t.Fatalf("second identity did not recover checkpoint: %+v", handoff.Context)
	}
	peer.call("chat_checkpoint", map[string]any{"project": "app", "text": "stale", "expected_revision": 0}, nil, true)
	checkpoint += " (peer verified)"
	peer.call("chat_checkpoint", map[string]any{"project": "app", "text": checkpoint, "expected_revision": 1}, nil, false)
	r.call("chat_workspace", map[string]any{"project": "app"}, &handoff, false)
	if handoff.Context.Text != checkpoint || handoff.Context.Revision != 2 {
		t.Fatal("caller could not resume peer checkpoint")
	}
	peer.session.Close()
	var crash Job
	r.call("chat_terminal_open", map[string]any{"project": "app", "request_id": "crash",
		"argv": []string{"bash", "-ec", "echo CRASH READY; sleep 300"}}, &crash, false)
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
	var interrupted terminalPage
	recovered.call("chat_terminal_attach", map[string]any{"project": "app", "job_id": crash.ID}, &interrupted, false)
	if interrupted.TerminalReady || !strings.Contains(interrupted.Log, "CRASH READY") {
		t.Fatalf("interrupted terminal could not be read after service restart: %+v", interrupted)
	}
	var workspace WorkspaceStatus
	recovered.call("chat_workspace", map[string]any{"project": "app"}, &workspace, false)
	if workspace.Context.Text != checkpoint || workspace.Context.Revision != 2 || !scopeGone(crash.ID) {
		t.Fatalf("restart did not recover state: %+v", workspace.Context)
	}
	recovered.require("app", recovered.command("app", "post-restart", "git", "rev-parse", "HEAD"), "succeeded", commit)
	recovered.call("chat_inspect", map[string]any{"project": "reference", "request_id": "recovered-index", "symbol": "Target"}, &inspection, false)
	assertIndex(t, recovered.require("reference", inspection, "succeeded", "Target"), 0, 4)
}

func verifyCrossIdentityWrites(t *testing.T, first, second *relayTest) {
	t.Helper()
	const path = "handoff.txt"
	first.call("chat_write", map[string]any{"project": "other", "path": path, "text": "base", "expected_sha256": "NEW"}, nil, false)
	var original FileResult
	second.call("chat_read", map[string]any{"project": "other", "path": path}, &original, false)
	if original.Text == nil || *original.Text != "base" {
		t.Fatal("second identity cannot read shared workspace")
	}
	type result struct {
		reply *mcp.CallToolResult
		err   error
		value string
	}
	results := make(chan result, 2)
	for i, client := range []*relayTest{first, second} {
		value := fmt.Sprintf("writer-%d", i)
		go func(client *relayTest, value string) {
			reply, err := client.session.CallTool(client.ctx, &mcp.CallToolParams{
				Name: "chat_write", Arguments: map[string]any{
					"project": "other", "path": path, "text": value, "expected_sha256": original.SHA,
				},
			})
			results <- result{reply: reply, err: err, value: value}
		}(client, value)
	}
	successes := 0
	var winner string
	for i := 0; i < 2; i++ {
		got := <-results
		if got.err != nil || got.reply == nil {
			t.Fatalf("write transport error: %v", got.err)
		}
		if !got.reply.IsError {
			successes++
			winner = got.value
		}
	}
	var current FileResult
	first.call("chat_read", map[string]any{"project": "other", "path": path}, &current, false)
	if successes != 1 || current.Text == nil || *current.Text != winner {
		t.Fatalf("expected one successful compare-and-swap, got %d; file: %+v", successes, current)
	}
}

func verifyTerminalResume(t *testing.T, opener, resumed *relayTest, commandID string) {
	t.Helper()
	var tty Job
	opener.call("chat_terminal_open", map[string]any{"project": "app", "request_id": "resume-bash"}, &tty, false)
	if err := opener.session.Close(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		resumed.call("chat_cancel", map[string]any{"project": "app", "job_id": tty.ID}, nil, false)
	}()

	var initial terminalPage
	resumed.call("chat_terminal_attach", map[string]any{"project": "app", "job_id": tty.ID,
		"limit": 0, "wait_seconds": 5}, &initial, false)
	if initial.Status != "running" || !initial.TerminalReady {
		t.Fatalf("terminal not ready after reconnect: %+v", initial)
	}
	var listing struct{ Processes []managedProcess }
	resumed.call("chat_processes", map[string]any{"project": "app"}, &listing, false)
	if len(listing.Processes) != 1 || listing.Processes[0].ID != tty.ID ||
		listing.Processes[0].Kind != "terminal" || !listing.Processes[0].TerminalReady {
		t.Fatalf("unable to recover the active terminal ID: %+v", listing)
	}
	resumed.call("chat_terminal_attach", map[string]any{"project": "other", "job_id": tty.ID}, nil, true)
	resumed.call("chat_terminal_attach", map[string]any{"project": "app", "job_id": commandID}, nil, true)
	resumed.call("chat_terminal_open", map[string]any{"project": "reference", "request_id": "readonly-pty"}, nil, true)

	send := func(id, text string, expectError bool) {
		t.Helper()
		var receipt terminalInputResult
		resumed.call("chat_terminal_input", map[string]any{"project": "app", "job_id": tty.ID,
			"text": text, "request_id": id}, &receipt, expectError)
		if !expectError && receipt.BytesWritten != len(text) {
			t.Fatalf("incomplete input: %+v", receipt)
		}
	}
	readUntil := func(offset int64, marker string) int64 {
		t.Helper()
		var output strings.Builder
		ctx, cancel := context.WithTimeout(resumed.ctx, 7*time.Second)
		defer cancel()
		reader := *resumed
		reader.ctx = ctx
		for {
			var page terminalPage
			reader.call("chat_terminal_attach", map[string]any{"project": "app", "job_id": tty.ID,
				"offset": offset, "wait_seconds": 2}, &page, false)
			if !page.TerminalReady || page.Status != "running" {
				t.Fatalf("terminal exited before %q: %+v", marker, page)
			}
			output.WriteString(page.Log)
			offset = page.NextOffset
			if strings.Contains(output.String(), marker) {
				return offset
			}
		}
	}
	increment := "relay_count=$((relay_count+1))\n"
	send("increment-once", increment, false)
	send("increment-once", increment, false)
	send("increment-once", "exit\n", true)
	send("foreground", "printf 'RECEIVED=%s\\n' \"$relay_count\"; sleep 300\n", false)
	offset := readUntil(0, "RECEIVED=1\r\n")
	send("interrupt", "\x03", false)
	send("after-interrupt", "printf 'AFTER-%s\\n' interrupt\n", false)
	readUntil(offset, "AFTER-interrupt\r\n")
	send("exit", "exit\n", false)
	resumed.require("app", tty, "succeeded", "AFTER-interrupt")
	resumed.call("chat_processes", map[string]any{"project": "app"}, &listing, false)
	if listing.Processes == nil || len(listing.Processes) != 0 || !scopeGone(tty.ID) {
		t.Fatalf("closed terminal still listed or running: %+v", listing)
	}
}

func TestTerminalInputResumesPartialUTF8(t *testing.T) {
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer reader.Close()
	defer writer.Close()
	manager := &Manager{config: Config{State: t.TempDir()}}
	id := newID()
	input := "🚀\n"
	project := &Project{name: "fixture", active: &operation{
		job: Job{ID: id}, tty: writer, pendingInput: "partial",
		inputReceipts: map[string]terminalInputReceipt{"partial": {digest: digest([]byte(input)), bytes: 1}},
	}}
	if _, err := manager.inputTerminal(project, id, "test", "new", "other\n"); err == nil {
		t.Fatal("accepted new terminal input while a previous write was incomplete")
	}
	for range 2 {
		receipt, err := manager.inputTerminal(project, id, "test", "partial", input)
		if err != nil || receipt.BytesWritten != len(input) {
			t.Fatalf("partial retry: %+v %v", receipt, err)
		}
	}
	if _, err := manager.inputTerminal(project, id, "test", "new", "done\n"); err != nil {
		t.Fatal(err)
	}
	writer.Close()
	if rest, err := io.ReadAll(reader); err != nil || string(rest) != input[1:]+"done\n" {
		t.Fatalf("unexpected bytes after resuming the original write: %q %v", rest, err)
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

func verifyLocalDashboard(t *testing.T, base string, job Job, logText string) {
	t.Helper()
	jobPath := "/dashboard/job?project=app&id=" + job.ID
	for _, probe := range []struct {
		name, method, path, host, header, value string
		status                                  int
	}{
		{name: "local HTML", method: http.MethodGet, path: "/dashboard", status: http.StatusOK},
		{name: "local log", method: http.MethodGet, path: jobPath, status: http.StatusOK},
		{name: "other workspace", method: http.MethodGet, path: "/dashboard/job?project=other&id=" + job.ID, status: http.StatusNotFound},
		{name: "no MCP", method: http.MethodPost, path: "/mcp", status: http.StatusNotFound},
		{name: "wrong host", method: http.MethodGet, path: jobPath, host: "test-relay.invalid", status: http.StatusForbidden},
		{name: "wrong origin", method: http.MethodGet, path: jobPath, header: "Origin", value: "https://test-relay.invalid", status: http.StatusForbidden},
		{name: "cross-site fetch", method: http.MethodGet, path: jobPath, header: "Sec-Fetch-Site", value: "cross-site", status: http.StatusForbidden},
		{name: "forwarded request", method: http.MethodGet, path: jobPath, header: "X-Forwarded-For", value: "127.0.0.1", status: http.StatusForbidden},
	} {
		t.Run(probe.name, func(t *testing.T) {
			req, err := http.NewRequest(probe.method, base+probe.path, nil)
			if err != nil {
				t.Fatal(err)
			}
			if probe.host != "" {
				req.Host = probe.host
			}
			if probe.header != "" {
				req.Header.Set(probe.header, probe.value)
			}
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			defer resp.Body.Close()
			if resp.StatusCode != probe.status {
				t.Fatalf("got HTTP %d, want %d", resp.StatusCode, probe.status)
			}
			switch probe.name {
			case "local HTML":
				body, err := io.ReadAll(resp.Body)
				if err != nil || !strings.Contains(string(body), "data-local-dashboard") || !strings.Contains(string(body), `<form id="connect" hidden>`) {
					t.Fatal("local dashboard did not disable its login form")
				}
			case "local log":
				var page dashboardLogPage
				err := json.NewDecoder(resp.Body).Decode(&page)
				if err != nil || page.ID != job.ID || !page.HasMore || len(page.Chunk) != dashboardLogPageSize || !strings.HasPrefix(logText, string(page.Chunk)) {
					t.Fatal("local dashboard did not return the scoped log page")
				}
			}
		})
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
	if len(listing.Tools) != 24 {
		t.Fatalf("new protocol returned %d tools", len(listing.Tools))
	}
	for _, name := range []string{"chat_processes", "chat_terminal_attach", "chat_terminal_open", "chat_job"} {
		if !slices.ContainsFunc(listing.Tools, func(tool struct{ Name string }) bool { return tool.Name == name }) {
			t.Fatalf("new protocol did not discover %s", name)
		}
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

func verifyHostApproval(t *testing.T, r, peer *relayTest, mcpBase, dashboardBase, connectorToken string, tail TailnetDashboardConfig) {
	t.Helper()
	var catalog map[string]HostOperation
	r.call("chat_host_operations", map[string]any{}, &catalog, false)
	if len(catalog) != 2 || catalog["fixture-status"].Argv[1] != "HOST_APPROVED_OK" || !catalog["relay-status"].AllowAlways {
		t.Fatal("missing fixed operation")
	}
	var a, retry HostAction
	input := map[string]any{"operation": "fixture-status", "request_id": "host-proof", "reason": "fixture approval"}
	r.call("chat_host_request", input, &a, false)
	r.call("chat_host_request", input, &retry, false)
	if a.Status != "pending" || a.ID != retry.ID {
		t.Fatalf("request not idempotent: %+v %+v", a, retry)
	}
	r.call("chat_host_request", map[string]any{"operation": "fixture-status", "request_id": "host-proof", "reason": "changed"}, nil, true)
	r.call("chat_host_request", map[string]any{"operation": "unknown", "request_id": "not-approved", "reason": "fixture"}, nil, true)
	peer.call("chat_host_get", map[string]any{"id": a.ID}, nil, true)
	tailBase := "http://127.0.0.1:" + strconv.Itoa(tail.Port)
	origin := "https://" + tail.Host
	decision := func(base, login, from, hash string, approve bool, status int) {
		t.Helper()
		payload, _ := json.Marshal(map[string]any{"id": a.ID, "digest": hash, "approve": approve})
		req, _ := http.NewRequest(http.MethodPost, base+"/dashboard/host-decision", bytes.NewReader(payload))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer "+connectorToken)
		if base == tailBase {
			req.Host = tail.Host
			req.Header.Set("X-Forwarded-Proto", "https")
			if login != "" {
				req.Header.Set("Tailscale-User-Login", login)
			}
		}
		if from != "" {
			req.Header.Set("Origin", from)
		}
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != status {
			t.Fatalf("decision status %d expected %d", resp.StatusCode, status)
		}
	}
	decision(dashboardBase, "", dashboardBase, a.Digest, true, 404)
	decision(tailBase, "", origin, a.Digest, true, 403)
	decision(tailBase, "other@example.invalid", origin, a.Digest, true, 403)
	decision(tailBase, tail.UserLogin, "https://different.invalid", a.Digest, true, 403)
	decision(tailBase, tail.UserLogin, "", a.Digest, true, 403)
	decision(tailBase, tail.UserLogin, origin, "wrong", true, 409)
	decision(mcpBase, "", mcpBase, a.Digest, true, 404)
	r.call("chat_host_get", map[string]any{"id": a.ID, "wait_seconds": 0}, &retry, false)
	if retry.Status != "pending" {
		t.Fatalf("unexpected approval: %+v", retry)
	}
	decision(tailBase, tail.UserLogin, origin, a.Digest, true, 200)
	r.call("chat_host_get", map[string]any{"id": a.ID, "wait_seconds": 15}, &retry, false)
	if retry.Status != "succeeded" || retry.ExitCode == nil || *retry.ExitCode != 0 || !strings.Contains(retry.Output, "HOST_APPROVED_OK") {
		t.Fatalf("host result: %+v", retry)
	}
	decision(tailBase, tail.UserLogin, origin, a.Digest, true, 409)
	a = HostAction{}
	r.call("chat_host_request", map[string]any{"operation": "fixture-status", "request_id": "host-deny", "reason": "denied fixture"}, &a, false)
	if a.Status != "pending" || a.ExitCode != nil || a.Output != "" {
		t.Fatalf("new request was not pending: %+v", a)
	}
	decision(tailBase, tail.UserLogin, origin, a.Digest, false, 200)
	var denied HostAction
	r.call("chat_host_get", map[string]any{"id": a.ID}, &denied, false)
	if denied.ID != a.ID || denied.Status != "denied" || denied.ExitCode != nil || denied.Output != "" || denied.Finished == 0 || denied.DecidedBy != "tailnet:"+tail.UserLogin {
		t.Fatalf("denied request executed: %+v", denied)
	}
}

func verifyHostGrant(t *testing.T, r, peer *relayTest, tail TailnetDashboardConfig) {
	t.Helper()
	base := "http://127.0.0.1:" + strconv.Itoa(tail.Port)
	origin := "https://" + tail.Host
	request := func(client *relayTest, op, id string) HostAction {
		var a HostAction
		client.call("chat_host_request", map[string]any{"operation": op, "request_id": id, "reason": "always approval fixture"}, &a, false)
		return a
	}
	get := func(client *relayTest, a HostAction) HostAction {
		var result HostAction
		client.call("chat_host_get", map[string]any{"id": a.ID, "wait_seconds": 15}, &result, false)
		return result
	}
	post := func(path string, body map[string]any, login, from string, want int) {
		t.Helper()
		payload, _ := json.Marshal(body)
		req, _ := http.NewRequest(http.MethodPost, base+path, bytes.NewReader(payload))
		req.Host = tail.Host
		req.Header.Set("X-Forwarded-Proto", "https")
		req.Header.Set("Tailscale-User-Login", login)
		req.Header.Set("Origin", from)
		req.Header.Set("Content-Type", "application/json")
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != want {
			raw, _ := io.ReadAll(resp.Body)
			t.Fatalf("grant endpoint %s: %d expected %d: %s", path, resp.StatusCode, want, raw)
		}
	}
	decide := func(a HostAction, mode string, want int) {
		post("/dashboard/host-decision", map[string]any{"id": a.ID, "digest": a.Digest, "mode": mode}, tail.UserLogin, origin, want)
	}
	unsafe := request(r, "fixture-status", "always-unsafe")
	decide(unsafe, "always", 409)
	decide(unsafe, "deny", 200)
	a := request(r, "relay-status", "always-first")
	if a.Status != "pending" {
		t.Fatalf("new permission bypassed: %+v", a)
	}
	decide(a, "always", 200)
	first := get(r, a)
	if first.Approval != "always" || first.ExitCode == nil || first.Status == "pending" || first.Status == "running" {
		t.Fatalf("grant not executed: %+v", first)
	}
	auto := request(r, "relay-status", "always-next")
	if auto.Approval != "automatic" || auto.Status != "running" {
		t.Fatalf("grant not reused: %+v", auto)
	}
	final := get(r, auto)
	if final.ExitCode == nil || final.Approval != "automatic" {
		t.Fatalf("automatic result missing: %+v", final)
	}
	replay := request(r, "relay-status", "always-next")
	if replay.ID != auto.ID {
		t.Fatal("automatic retry duplicated")
	}
	other := request(peer, "relay-status", "always-peer")
	if other.Status != "pending" {
		t.Fatal("cross identity automatic approval")
	}
	decide(other, "deny", 200)
	req, _ := http.NewRequest(http.MethodGet, base+"/dashboard/host-actions", nil)
	req.Host = tail.Host
	req.Header.Set("X-Forwarded-Proto", "https")
	req.Header.Set("Tailscale-User-Login", tail.UserLogin)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	var listing struct {
		Grants []hostGrantView `json:"grants"`
	}
	err = json.NewDecoder(resp.Body).Decode(&listing)
	resp.Body.Close()
	if err != nil || resp.StatusCode != 200 || len(listing.Grants) != 1 || !listing.Grants[0].Active {
		t.Fatalf("missing grant listing: %+v %v", listing, err)
	}
	revocation := map[string]any{"id": listing.Grants[0].ID}
	post("/dashboard/host-revoke", revocation, "other@example.invalid", origin, 403)
	post("/dashboard/host-revoke", revocation, tail.UserLogin, "https://other.invalid", 403)
	post("/dashboard/host-revoke", revocation, tail.UserLogin, origin, 200)
	after := request(r, "relay-status", "always-revoked")
	if after.Status != "pending" {
		t.Fatal("revocation ineffective")
	}
	decide(after, "deny", 200)
	t.Log("always allow, exact requester, replay, unsafe denial, revocation verified")
}
