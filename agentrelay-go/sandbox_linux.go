package main

import (
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"
)

type exitStatus int

func (s exitStatus) Error() string { return fmt.Sprintf("exit status %d", s) }

func checkArgs(argv []string) error {
	if len(argv) == 0 || len(argv) > 100 || argv[0] == "" {
		return errors.New("expected 1–100 command arguments")
	}
	total := 0
	for _, arg := range argv {
		total += len(arg)
		if len(arg) > 48000 || total > 48000 || strings.ContainsRune(arg, 0) {
			return errors.New("invalid or oversized command arguments")
		}
	}
	return nil
}

type sandboxRequest struct {
	Artifacts                           ArtifactPolicy
	Job, Workspace, Cwd, Cache, Browser string
	IndexCache, GoToolchain, Gopls      string
	GoBuildToolchain                    string
	BuildRuntimes                       BuildRuntimes
	Identity                            identity
	Argv                                []string
	ReadOnly, Terminal, Internal        bool
}

func encodeSandbox(request sandboxRequest) (string, error) {
	raw, err := json.Marshal(request)
	if err != nil {
		return "", err
	}
	return base64.StdEncoding.EncodeToString(raw), nil
}

func hostEnv() []string {
	run := "/run/user/" + strconv.Itoa(os.Getuid())
	return []string{"PATH=/usr/bin:/bin", "LANG=C.UTF-8", "XDG_RUNTIME_DIR=" + run,
		"DBUS_SESSION_BUS_ADDRESS=unix:path=" + run + "/bus"}
}

func scopeUnit(id string) string { return "agentrelay-" + id + ".scope" }

func scopeGone(id string) bool {
	if !idPattern.MatchString(id) {
		return false
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/systemctl", "--user", "show", "--property=ActiveState",
		"--value", scopeUnit(id))
	cmd.Env = hostEnv()
	out, _ := cmd.Output()
	value := strings.TrimSpace(string(out))
	return value == "inactive" || value == "failed"
}

func stopScope(id string) {
	if !idPattern.MatchString(id) {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/systemctl", "--user", "stop", scopeUnit(id))
	cmd.Env = hostEnv()
	_ = cmd.Run()
}

func verifyCgroup(id string) error {
	bad := errors.New("AgentRelay cgroup limits are missing")
	info, err := os.ReadFile("/proc/self/cgroup")
	if err != nil || !idPattern.MatchString(id) {
		return bad
	}
	var path string
	for _, line := range strings.Split(string(info), "\n") {
		if row, ok := strings.CutPrefix(line, "0::"); ok && filepath.Base(row) == scopeUnit(id) {
			path = filepath.Join("/sys/fs/cgroup", strings.TrimPrefix(row, "/"))
		}
	}
	if path == "" || !within(path, "/sys/fs/cgroup") {
		return bad
	}
	for _, limit := range []struct {
		file string
		max  int64
		cpu  bool
	}{{"cpu.max", 0, true}, {"memory.max", 1 << 30, false}, {"pids.max", 128, false}} {
		raw, err := os.ReadFile(filepath.Join(path, limit.file))
		fields := strings.Fields(string(raw))
		if err != nil || len(fields) == 0 {
			return bad
		}
		value, err := strconv.ParseInt(fields[0], 10, 64)
		if err != nil || value < 1 {
			return bad
		}
		maximum := limit.max
		if limit.cpu {
			if len(fields) != 2 {
				return bad
			}
			maximum, err = strconv.ParseInt(fields[1], 10, 64)
		}
		if err != nil || value > maximum {
			return bad
		}
	}
	return nil
}

func socketFilter() ([]unix.SockFilter, error) {
	var architecture uint32
	switch runtime.GOARCH {
	case "amd64":
		architecture = unix.AUDIT_ARCH_X86_64
	case "arm64":
		architecture = unix.AUDIT_ARCH_AARCH64
	default:
		return nil, errors.New("unsupported sandbox architecture")
	}
	load := func(offset uint32) unix.SockFilter {
		return unix.SockFilter{Code: unix.BPF_LD | unix.BPF_W | unix.BPF_ABS, K: offset}
	}
	equal := func(value uint32, yes, no uint8) unix.SockFilter {
		return unix.SockFilter{Code: unix.BPF_JMP | unix.BPF_JEQ | unix.BPF_K, K: value, Jt: yes, Jf: no}
	}
	ret := func(value uint32) unix.SockFilter {
		return unix.SockFilter{Code: unix.BPF_RET | unix.BPF_K, K: value}
	}
	kill := ret(unix.SECCOMP_RET_KILL_PROCESS)
	deny := ret(unix.SECCOMP_RET_ERRNO | uint32(unix.EPERM))
	allow := ret(unix.SECCOMP_RET_ALLOW)
	filter := []unix.SockFilter{load(4), equal(architecture, 1, 0), kill, load(0)}
	if runtime.GOARCH == "amd64" {
		filter = append(filter, unix.SockFilter{
			Code: unix.BPF_JMP | unix.BPF_JGE | unix.BPF_K, Jf: 1, K: 0x40000000,
		}, kill)
	}
	for _, number := range []uint32{unix.SYS_IO_URING_SETUP, unix.SYS_IO_URING_ENTER, unix.SYS_IO_URING_REGISTER} {
		filter = append(filter, equal(number, 0, 1), deny)
	}
	for _, number := range []uint32{unix.SYS_SOCKET, unix.SYS_SOCKETPAIR} {
		filter = append(filter, equal(number, 0, 6), load(16),
			equal(unix.AF_UNIX, 3, 0), equal(unix.AF_INET, 2, 0), equal(unix.AF_INET6, 1, 0), deny, allow)
	}
	return append(filter, allow), nil
}

func seccompFile() (*os.File, error) {
	program, err := socketFilter()
	if err != nil {
		return nil, err
	}
	fd, err := unix.MemfdCreate("agentrelay-seccomp", unix.MFD_CLOEXEC)
	if err != nil {
		return nil, err
	}
	file := os.NewFile(uintptr(fd), "agentrelay-seccomp")
	if err := binary.Write(file, binary.LittleEndian, program); err != nil {
		file.Close()
		return nil, err
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		file.Close()
		return nil, err
	}
	return file, nil
}

func launch(encoded string) error {
	var request sandboxRequest
	payload, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil || json.Unmarshal(payload, &request) != nil {
		return errors.New("invalid sandbox request")
	}
	if err := verifyCgroup(request.Job); err != nil {
		return err
	}
	work, err := openDirectory(request.Workspace)
	if err != nil {
		return err
	}
	defer work.Close()
	var stat unix.Stat_t
	if err := unix.Fstat(int(work.Fd()), &stat); err != nil ||
		(identity{Device: stat.Dev, Inode: stat.Ino}) != request.Identity {
		return errors.New("workspace identity changed")
	}
	if err := scanWorkspace(work, true); err != nil {
		return err
	}
	filter, err := seccompFile()
	if err != nil {
		return err
	}
	defer filter.Close()
	for _, file := range []*os.File{filter, work} {
		if _, err := unix.FcntlInt(file.Fd(), unix.F_SETFD, 0); err != nil {
			return err
		}
	}
	command := []string{"/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
		"--die-with-parent", "--new-session", "--cap-drop", "ALL", "--seccomp", strconv.Itoa(int(filter.Fd())),
		"--hostname", "agentrelay", "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local"}
	for _, path := range []string{"/bin", "/sbin", "/lib", "/lib64"} {
		if _, err := os.Stat(path); err == nil {
			command = append(command, "--ro-bind", path, path)
		}
	}
	bind := "--bind-fd"
	if request.ReadOnly {
		bind = "--ro-bind-fd"
	}
	command = append(command, "--proc", "/proc", "--dev", "/dev", "--size", "268435456", "--tmpfs", "/tmp",
		bind, strconv.Itoa(int(work.Fd())), "/work", "--chdir", "/work/"+request.Cwd, "--clearenv")
	for _, item := range [][2]string{{"PATH", "/usr/bin:/bin"}, {"LANG", "C.UTF-8"}, {"HOME", "/tmp"},
		{"GIT_CONFIG_NOSYSTEM", "1"}, {"GIT_CONFIG_GLOBAL", "/dev/null"}, {"GIT_TERMINAL_PROMPT", "0"},
		{"GIT_AUTHOR_NAME", "AgentRelay"}, {"GIT_AUTHOR_EMAIL", "agentrelay@localhost"},
		{"GIT_COMMITTER_NAME", "AgentRelay"}, {"GIT_COMMITTER_EMAIL", "agentrelay@localhost"},
		{"NPM_CONFIG_USERCONFIG", "/tmp/.npm-user"}, {"NPM_CONFIG_GLOBALCONFIG", "/tmp/.npm-global"},
		{"NPM_CONFIG_OFFLINE", "true"}, {"TERM", "xterm"}} {
		command = append(command, "--setenv", item[0], item[1])
	}
	if request.Cache != "" {
		command = append(command, "--ro-bind", request.Cache, "/deps")
	}
	if request.Browser != "" {
		command = append(command, "--ro-bind", request.Browser, "/browser")
	}
	if request.IndexCache != "" {
		command = append(command, "--bind", request.IndexCache, "/analysis-cache")
	}
	if request.GoBuildToolchain != "" {
		command = append(command, "--ro-bind", request.GoBuildToolchain, "/go-toolchain",
			"--setenv", "GOROOT", "/go-toolchain",
			"--setenv", "GOTOOLCHAIN", "local", "--setenv", "GOPROXY", "off",
			"--setenv", "GOSUMDB", "off", "--setenv", "GOTELEMETRY", "off", "--setenv", "GOVCS", "*:off")
	}
	command = append(command, request.BuildRuntimes.sandboxArgs(request.GoBuildToolchain != "")...)
	if request.Gopls != "" {
		command = append(command, "--ro-bind", request.Gopls, "/lsp/gopls", "--ro-bind", request.GoToolchain, "/lsp/go")
	}
	if request.Internal || request.Terminal {
		self, err := os.Executable()
		if err != nil {
			return err
		}
		command = append(command, "--ro-bind", self, "/relay")
	}
	argv := request.Argv
	if request.Terminal {
		argv = append([]string{"/relay", "__terminal"}, argv...)
	}
	limit := "268435456"
	if request.Artifacts.Directory != "" {
		var files []*os.File
		command, files, err = request.Artifacts.mounts(command)
		for _, f := range files {
			defer f.Close()
		}
		if err != nil {
			return err
		}
		limit = strconv.Itoa(maxWorkspace)
	}
	command = append(command, "--", "/usr/bin/prlimit", "--fsize="+limit+":"+limit,
		"--nofile=512:512", "--core=0:0", "--")
	return unix.Exec(command[0], append(command, argv...), hostEnv())
}

func launchTerminal(argv []string) error {
	if err := checkArgs(argv); err != nil {
		return err
	}
	// The PID-namespace init may already be a session leader.
	if session, err := unix.Getsid(0); err != nil || session != os.Getpid() {
		if _, err := unix.Setsid(); err != nil {
			return err
		}
	}
	if err := unix.IoctlSetInt(0, unix.TIOCSCTTY, 0); err != nil {
		return err
	}
	bin, err := exec.LookPath(argv[0])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return exitStatus(127)
	}
	return unix.Exec(bin, argv, os.Environ())
}
