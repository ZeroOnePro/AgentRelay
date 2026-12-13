package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/creack/pty"
	"golang.org/x/sys/unix"
)

type Diagnostics struct {
	Issues []map[string]string `json:"issues"`
	Counts map[string]int      `json:"tap_counts"`
}

var (
	tapCount        = regexp.MustCompile(`^[#ℹ] (tests|suites|pass|fail|cancelled|skipped|todo)\s+(\d+)$`)
	location        = regexp.MustCompile(`^([^[:space:]:]+):(\d+)(?::(\d+))?:\s*(.{1,400})$`)
	goFailure       = regexp.MustCompile(`^--- FAIL: \S+`)
	cargoFailure    = regexp.MustCompile(`^test .+ \.\.\. FAILED$`)
	pytestFailure   = regexp.MustCompile(`^FAILED \S+`)
	gradleFailure   = regexp.MustCompile(`^> Task \S+ FAILED$`)
	unittestFailure = regexp.MustCompile(`^(FAIL|ERROR): \S+`)
)

func diagnostics(path string) Diagnostics {
	result := Diagnostics{Issues: []map[string]string{}, Counts: make(map[string]int)}
	f, err := os.Open(path)
	if err != nil {
		return result
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return result
	}
	_, _ = f.Seek(max(info.Size()-(64<<10), 0), io.SeekStart)
	tail, _ := io.ReadAll(io.LimitReader(f, 64<<10))
	for _, line := range strings.Split(strings.ToValidUTF8(string(tail), "\uFFFD"), "\n") {
		line = strings.TrimSpace(line)
		if fields := tapCount.FindStringSubmatch(line); len(fields) != 0 {
			if count, err := strconv.Atoi(fields[2]); err == nil {
				result.Counts[fields[1]] = count
			}
		}
		if len(result.Issues) >= 20 {
			continue
		}
		if fields := location.FindStringSubmatch(line); len(fields) != 0 {
			result.Issues = append(result.Issues, map[string]string{
				"path": fields[1], "line": fields[2], "column": fields[3], "message": fields[4]})
		} else if strings.HasPrefix(line, "not ok ") || strings.HasPrefix(line, "AssertionError") ||
			strings.HasPrefix(line, "Error [") || strings.HasPrefix(line, "npm ERR!") ||
			goFailure.MatchString(line) || cargoFailure.MatchString(line) || pytestFailure.MatchString(line) ||
			gradleFailure.MatchString(line) || unittestFailure.MatchString(line) {
			runes := []rune(line)
			result.Issues = append(result.Issues, map[string]string{"message": string(runes[:min(len(runes), 400)])})
		}
	}
	return result
}

type boundedLog struct {
	mu   sync.Mutex
	file *os.File
	left int
	full chan struct{}
}

func (w *boundedLog) Write(data []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	n, err := w.file.Write(data[:min(len(data), w.left)])
	w.left -= n
	if err != nil {
		return n, err
	}
	if len(data) > n {
		select {
		case <-w.full:
		default:
			close(w.full)
		}
	}
	return len(data), nil
}

func contextStatus(ctx context.Context) string {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return "timeout"
	}
	if ctx.Err() != nil {
		return "cancelled"
	}
	return "failed"
}

func (m *Manager) run(ctx context.Context, p *Project, op *operation, opts Settings, guard *os.File) {
	defer m.jobs.Done()
	defer func() { <-m.admission }()
	defer guard.Close()
	defer op.cancel()
	job := op.job
	logPath := filepath.Join(p.state, job.ID+".log")
	defer func() {
		p.mu.Lock()
		defer p.mu.Unlock()
		if job.Status == "cleanup_pending" || job.Status == "storage_limit" {
			p.quarantined = true
		}
		job.FinishedAt = timestamp()
		if !opts.Inspection {
			job.Diagnostics = diagnostics(logPath)
		}
		if err := p.save(job); err != nil {
			p.quarantined = true
			log.Printf("AgentRelay could not persist final job status: %v", err)
		}
		p.active = nil
		m.audit(p.name, job.Client, "finished", map[string]any{"job": job.ID, "status": job.Status, "exit_code": job.ExitCode})
	}()
	select {
	case m.workers <- struct{}{}:
		defer func() { <-m.workers }()
	case <-ctx.Done():
		job.Status = "cancelled"
		return
	}
	if ctx.Err() != nil {
		job.Status = "cancelled"
		return
	}
	job.StartedAt, job.Status = timestamp(), "running"
	p.mu.Lock()
	err := p.save(job)
	p.mu.Unlock()
	if err != nil {
		job.Status = "failed"
		return
	}
	ctx, cancel := context.WithTimeout(ctx, opts.Limits)
	defer cancel()
	file, err := os.OpenFile(logPath, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		job.Status = "failed"
		return
	}
	defer file.Close()
	output := &boundedLog{file: file, left: maxLog, full: make(chan struct{})}
	settings := sandboxRequest{Job: job.ID, Workspace: p.work, Cwd: opts.Cwd, Identity: p.identity,
		Argv: opts.Argv, ReadOnly: opts.Inspection, Terminal: opts.Kind == "terminal", Internal: opts.Internal}
	switch opts.Kind {
	case "inspection":
		cache := filepath.Join(p.state, "declaration-index")
		if err := privateDir(cache); err == nil {
			settings.IndexCache = cache
		}
	case "code_navigation":
		settings.Gopls = m.config.Gopls
		settings.GoToolchain = m.config.GoToolchain
	}
	if opts.Kind == "command" || opts.Kind == "terminal" {
		settings.GoBuildToolchain = m.config.GoBuildToolchain
		if policy, ok := m.config.artifactPolicy(p.name); ok && !p.readOnly {
			prepErr := policy.prepare()
			if prepErr == nil {
				settings.Artifacts = policy
			}
			if opts.Kind == "command" && !opts.Internal && len(opts.Argv) > 0 && opts.Argv[0] == "agentrelay-export" {
				code := 1
				job.Status = "failed"
				if prepErr != nil {
					fmt.Fprintln(output, "Artifact directory unavailable")
				} else if err := policy.export(ctx, p, opts.Argv); err != nil {
					fmt.Fprintln(output, "Export failed:", err)
				} else {
					code = 0
					job.Status = "succeeded"
					fmt.Fprintln(output, "Published", opts.Argv[1], opts.Argv[2])
				}
				job.ExitCode = &code
				return
			}
		}
		settings.BuildRuntimes = m.config.BuildRuntimes
	}
	if opts.Kind == "npm_install" {
		settings.BuildRuntimes.Node = m.config.BuildRuntimes.Node
	}
	if m.config.Browser != "" {
		settings.Browser = filepath.Dir(m.config.Browser)
	}
	if opts.Kind == "npm_install" {
		folder, err := os.MkdirTemp(m.config.State, ".npm-")
		if err == nil {
			defer os.RemoveAll(folder)
			settings.Cache, err = npmCache(ctx, folder, p, opts.Cwd)
		}
		if err != nil {
			fmt.Fprintln(output, "Dependency preparation failed:", err)
			job.Status = contextStatus(ctx)
			return
		}
		fmt.Fprintln(output, "Verified registry tarballs against package-lock.json")
	}
	personal := m.config.Personal && (job.Client == "chatgpt-tunnel" || job.Client == "claude-local") && !p.readOnly && (opts.Kind == "command" || opts.Kind == "terminal")
	job.Status, job.ExitCode = runManagedJob(ctx, p, op, settings, opts, output, personal)
}

func runManagedJob(ctx context.Context, p *Project, op *operation, request sandboxRequest, opts Settings, output *boundedLog, personal bool) (string, *int) {
	launch := sandboxCommand
	if personal {
		launch = personalCommand
	}
	cmd, err := launch(request, opts.Limits)
	if err != nil {
		fmt.Fprintln(output, err)
		return "failed", nil
	}
	if ctx.Err() != nil {
		return contextStatus(ctx), nil
	}
	var master, slave *os.File
	if request.Terminal {
		master, slave, err = pty.Open()
		if err != nil {
			fmt.Fprintln(output, err)
			return "failed", nil
		}
		defer master.Close()
		defer slave.Close()
		if err := pty.Setsize(slave, &pty.Winsize{Rows: opts.Rows, Cols: opts.Columns}); err != nil {
			fmt.Fprintln(output, err)
			return "failed", nil
		}
		if err := controlTerminal(master, func(fd int) error { return unix.SetNonblock(fd, true) }); err != nil {
			fmt.Fprintln(output, err)
			return "failed", nil
		}
		cmd.Stdin, cmd.Stdout, cmd.Stderr = slave, slave, slave
	} else {
		cmd.Stdout, cmd.Stderr = output, output
	}
	if err := cmd.Start(); err != nil {
		fmt.Fprintln(output, err)
		return "failed", nil
	}
	ready := make(chan struct{})
	if master != nil {
		slave.Close()
		p.mu.Lock()
		op.tty = master
		p.mu.Unlock()
		go func() {
			_, _ = io.Copy(output, master)
			close(ready)
		}()
		defer func() {
			p.mu.Lock()
			op.tty = nil
			master.Close()
			p.mu.Unlock()
		}()
	} else {
		close(ready)
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	var status string
	var code *int
	waited := false
	for status == "" {
		select {
		case <-ctx.Done():
			status = contextStatus(ctx)
		case <-output.full:
			status = "log_limit"
		case <-tick.C:
			if personal {
				continue
			}
			if err := checkSize(p.work); err != nil {
				status = storageStatus(err)
			}
		case err := <-done:
			waited = true
			value := cmd.ProcessState.ExitCode()
			code = &value
			status = "succeeded"
			if err != nil {
				status = "failed"
			}
		}
	}
	if !waited {
		// Reap the launcher before stopping its unit so it cannot start a scope afterward.
		_ = unix.Kill(-cmd.Process.Pid, unix.SIGKILL)
		<-done
	}
	if !scopeGone(request.Job) {
		stopScope(request.Job)
		if !scopeGone(request.Job) {
			if master != nil {
				master.Close()
				<-ready
			}
			return "cleanup_pending", nil
		}
	}
	select {
	case <-ready:
	case <-time.After(750 * time.Millisecond):
		master.Close()
		<-ready
	}
	if !personal {
		if err := checkSize(p.work); err != nil {
			return storageStatus(err), nil
		}
	}
	select {
	case <-output.full:
		return "log_limit", nil
	default:
		return status, code
	}
}

func storageStatus(err error) string {
	if errors.Is(err, errStorage) {
		return "storage_limit"
	}
	return "cleanup_pending"
}

func sandboxCommand(request sandboxRequest, duration time.Duration) (*exec.Cmd, error) {
	self, err := os.Executable()
	if err != nil {
		return nil, err
	}
	payload, err := encodeSandbox(request)
	if err != nil {
		return nil, err
	}
	cmd := exec.Command("/usr/bin/systemd-run", "--user", "--scope", "--quiet",
		"--unit="+scopeUnit(request.Job), "--property=CPUQuota=100%", "--property=MemoryMax=1G",
		"--property=TasksMax=128", "--property=RuntimeMaxSec="+strconv.Itoa(int(duration/time.Second)+10),
		"--", self, "__sandbox", payload)
	cmd.Env = hostEnv()
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = time.Second
	return cmd, nil
}

func (m *Manager) cancel(p *Project, id, actor string) (map[string]any, error) {
	if !idPattern.MatchString(id) {
		return nil, errors.New("invalid job ID")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.active != nil && p.active.job.ID == id {
		p.active.cancel()
		m.audit(p.name, actor, "cancel_requested", map[string]any{"job": id})
		return map[string]any{"id": id, "cancel_requested": true}, nil
	}
	var job Job
	if err := readJSON(filepath.Join(p.state, id+".job"), &job); err != nil {
		return nil, err
	}
	return map[string]any{"id": id, "status": job.Status, "cancel_requested": false}, nil
}

func terminalDimensions(rows, columns int) (*pty.Winsize, error) {
	if rows < 10 || rows > 300 || columns < 20 || columns > 500 {
		return nil, errors.New("terminal size exceeds bounds")
	}
	return &pty.Winsize{Rows: uint16(rows), Cols: uint16(columns)}, nil
}

// controlTerminal keeps the PTY in Go's poller. Calling File.Fd would
// switch the descriptor to blocking mode, including during a resize.
func controlTerminal(file *os.File, control func(int) error) error {
	descriptor, err := file.SyscallConn()
	if err != nil {
		return err
	}
	var controlErr error
	if err := descriptor.Control(func(fd uintptr) { controlErr = control(int(fd)) }); err != nil {
		return err
	}
	return controlErr
}

func (m *Manager) resizeTerminal(p *Project, id, actor string, size *pty.Winsize) (map[string]any, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.active == nil || p.active.job.ID != id || p.active.tty == nil {
		return nil, errors.New("job has no active PTY")
	}
	if err := controlTerminal(p.active.tty, func(fd int) error {
		return unix.IoctlSetWinsize(fd, unix.TIOCSWINSZ, &unix.Winsize{Row: size.Rows, Col: size.Cols})
	}); err != nil {
		return nil, err
	}
	m.audit(p.name, actor, "terminal_resized", map[string]any{"job": id, "rows": size.Rows, "columns": size.Cols})
	return map[string]any{"id": id, "rows": size.Rows, "columns": size.Cols}, nil
}

type terminalInputReceipt struct {
	digest string
	bytes  int
}

type terminalInputResult struct {
	ID           string `json:"id"`
	BytesWritten int    `json:"bytes_written"`
}

func (m *Manager) inputTerminal(p *Project, id, actor, request, input string) (terminalInputResult, error) {
	if request != "" && !requestPattern.MatchString(request) {
		return terminalInputResult{}, errors.New("invalid terminal input request ID")
	}
	if len(input) == 0 || len(input) > 4096 || !validText([]byte(input)) {
		return terminalInputResult{}, errors.New("expected 1–4096 UTF-8 input bytes")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	op := p.active
	if op == nil || op.job.ID != id || op.tty == nil {
		return terminalInputResult{}, errors.New("job has no active PTY")
	}
	data := []byte(input)
	var receipt terminalInputReceipt
	if request != "" {
		sha := digest(data)
		previous, exists := op.inputReceipts[request]
		if exists && sha != previous.digest {
			return terminalInputResult{}, errors.New("terminal input request ID already used for different text")
		}
		if !exists && len(op.inputReceipts) >= 1024 {
			return terminalInputResult{}, errors.New("terminal input request limit reached")
		}
		receipt = terminalInputReceipt{digest: sha, bytes: previous.bytes}
		if receipt.bytes == len(data) {
			return terminalInputResult{ID: id, BytesWritten: receipt.bytes}, nil
		}
	}
	if op.pendingInput != "" && op.pendingInput != request {
		return terminalInputResult{}, errors.New("retry the previous partially accepted terminal input first")
	}
	var count int
	err := controlTerminal(op.tty, func(fd int) error {
		var err error
		count, err = unix.Write(fd, data[receipt.bytes:])
		return err
	})
	if errors.Is(err, unix.EAGAIN) {
		return terminalInputResult{ID: id, BytesWritten: receipt.bytes}, nil
	}
	if err != nil {
		return terminalInputResult{}, err
	}
	receipt.bytes += count
	if request != "" && count > 0 {
		if op.inputReceipts == nil {
			op.inputReceipts = make(map[string]terminalInputReceipt)
		}
		op.inputReceipts[request] = receipt
		op.pendingInput = ""
		if receipt.bytes < len(data) {
			op.pendingInput = request
		}
	}
	m.audit(p.name, actor, "terminal_input", map[string]any{"job": id, "bytes": count})
	return terminalInputResult{ID: id, BytesWritten: receipt.bytes}, nil
}
