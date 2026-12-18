package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

var (
	projectPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,62}$`)
	requestPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`)
	idPattern      = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

type Config struct {
	PersonalProjects   map[string]string         `json:"personal_projects,omitempty"`
	Personal           bool                      `json:"personal_instance,omitempty"`
	ArtifactRoot       string                    `json:"artifact_root,omitempty"`
	Artifacts          map[string]ArtifactPolicy `json:"project_artifacts,omitempty"`
	HostOperations     *HostOperationsConfig     `json:"host_operations,omitempty"`
	ReleaseMaintenance bool                      `json:"release_maintenance,omitempty"`
	ReleaseCandidates  []string                  `json:"release_candidates,omitempty"`
	Workspace          string                    `json:"workspace"`
	State              string                    `json:"state"`
	Sources            map[string]string         `json:"source_projects"`
	ReadOnly           []string                  `json:"read_only_projects"`
	Registry           bool                      `json:"npm_registry"`
	Browser            string                    `json:"browser_executable"`
	Gopls              string                    `json:"go_lsp_executable,omitempty"`
	GoToolchain        string                    `json:"go_lsp_toolchain,omitempty"`
	GoBuildToolchain   string                    `json:"go_build_toolchain,omitempty"`
	BuildRuntimes      BuildRuntimes             `json:"build_runtimes,omitempty"`
	Workers            int                       `json:"workers"`
	Auth               AuthConfig                `json:"auth"`
	LocalDashboardPort int                       `json:"local_dashboard_port,omitempty"`
	TailnetDashboard   *TailnetDashboardConfig   `json:"tailnet_dashboard,omitempty"`
}

func absolute(value, fallback string) (string, error) {
	if value == "" {
		value = fallback
	}
	if strings.HasPrefix(value, "~/") {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		value = filepath.Join(home, value[2:])
	}
	if !filepath.IsAbs(value) || strings.ContainsRune(value, '\x00') {
		return "", errors.New("configuration paths must be absolute")
	}
	return filepath.Clean(value), nil
}

func within(path, root string) bool {
	relative, err := filepath.Rel(root, path)
	return err == nil && relative != ".." && !strings.HasPrefix(relative, "../")
}

func validateLayout(config Config) (Config, error) {
	if err := config.validatePersonal(); err != nil {
		return config, err
	}
	if port := config.LocalDashboardPort; port != 0 && (port < 1024 || port > 65535) {
		return config, errors.New("local dashboard port must be 0 or between 1024 and 65535")
	}
	if config.TailnetDashboard != nil {
		if err := config.TailnetDashboard.validate(); err != nil {
			return config, err
		}
		if config.TailnetDashboard.Port == config.LocalDashboardPort {
			return config, errors.New("local and Tailscale dashboard listeners need separate ports")
		}
	}
	var err error
	if config.Workspace, err = absolute(config.Workspace, "~/workspace/.agentrelay"); err != nil {
		return config, err
	}
	if config.State, err = absolute(config.State, "~/.local/state/agentrelay"); err != nil {
		return config, err
	}
	if within(config.Workspace, config.State) || within(config.State, config.Workspace) {
		return config, errors.New("workspace and private state must be separate")
	}
	if config.ArtifactRoot != "" {
		root := config.ArtifactRoot
		real, err := filepath.EvalSymlinks(root)
		if err != nil || root != real || !filepath.IsAbs(root) || within(root, config.Workspace) || within(config.Workspace, root) || within(root, config.State) || within(config.State, root) {
			return config, errors.New("invalid dedicated artifact root")
		}
	}
	for name, a := range config.Artifacts {
		real, err := filepath.EvalSymlinks(a.Directory)
		_, patternErr := regexp.Compile("^(?:" + a.Pattern + ")$")
		if !projectPattern.MatchString(name) || err != nil || real != a.Directory || !filepath.IsAbs(real) || patternErr != nil || a.Pattern == "" {
			return config, errors.New("invalid artifact policy")
		}
		for _, root := range []string{config.State, config.Workspace} {
			if within(real, root) || within(root, real) {
				return config, errors.New("artifact directory overlaps private storage")
			}
		}
	}
	if config.Workers == 0 {
		config.Workers = max(2, min(4, runtime.NumCPU()))
	}
	if config.Workers < 1 || config.Workers > 8 {
		return config, errors.New("workers must be 1–8")
	}
	for name, source := range config.Sources {
		if !projectPattern.MatchString(name) {
			return config, errors.New("invalid import name")
		}
		resolved, err := absolute(source, "")
		if err != nil {
			return config, err
		}
		actual, err := filepath.EvalSymlinks(resolved)
		if err != nil || actual != resolved {
			return config, errors.New("choose a real locally approved source directory")
		}
		for _, root := range []string{config.Workspace, config.State} {
			if within(actual, root) || within(root, actual) {
				return config, errors.New("import source must be separate from managed workspaces and private state")
			}
		}
		config.Sources[name] = actual
	}
	for _, name := range config.ReadOnly {
		if !projectPattern.MatchString(name) {
			return config, errors.New("invalid read-only project name")
		}
	}
	if config.Browser != "" {
		config.Browser, err = absolute(config.Browser, "")
		if err != nil {
			return config, err
		}
		actual, err := filepath.EvalSymlinks(config.Browser)
		bin, directory := filepath.Base(config.Browser), filepath.Dir(config.Browser)
		if err != nil || actual != config.Browser ||
			(bin != "chrome" && bin != "chrome-headless-shell") ||
			(!strings.HasPrefix(filepath.Base(directory), "chrome-linux") &&
				!strings.HasPrefix(filepath.Base(directory), "chrome-headless-shell-linux")) ||
			unix.Access(config.Browser, unix.X_OK) != nil {
			return config, errors.New("choose an installed Chromium binary in a dedicated runtime directory")
		}
		for _, root := range []string{config.Workspace, config.State} {
			if within(directory, root) || within(root, directory) {
				return config, errors.New("Chromium runtime must be separate from managed workspaces and private state")
			}
		}
	}
	if config.Gopls != "" || config.GoToolchain != "" {
		if config.Gopls, err = absolute(config.Gopls, ""); err != nil {
			return config, err
		}
		if config.GoToolchain, err = absolute(config.GoToolchain, ""); err != nil {
			return config, err
		}
		if !localToolPath(config.GoToolchain, true) || !localToolPath(config.Gopls, false) ||
			!localToolPath(filepath.Join(config.GoToolchain, "bin/go"), false) ||
			!localToolPath(filepath.Join(config.GoToolchain, "src/runtime"), true) {
			return config, errors.New("configure canonical local gopls and a dedicated Go distribution")
		}
		for _, root := range []string{config.Workspace, config.State} {
			if within(config.GoToolchain, root) || within(root, config.GoToolchain) || within(config.Gopls, root) {
				return config, errors.New("Go language tooling must be separate from workspace and state")
			}
		}
	}
	if config.GoBuildToolchain != "" {
		if config.GoBuildToolchain, err = absolute(config.GoBuildToolchain, ""); err != nil {
			return config, err
		}
		if !localToolPath(config.GoBuildToolchain, true) ||
			!localToolPath(filepath.Join(config.GoBuildToolchain, "bin/go"), false) ||
			!localToolPath(filepath.Join(config.GoBuildToolchain, "src/runtime"), true) {
			return config, errors.New("configure a canonical dedicated Go build distribution")
		}
		for _, root := range []string{config.Workspace, config.State} {
			if within(config.GoBuildToolchain, root) || within(root, config.GoBuildToolchain) {
				return config, errors.New("Go build tooling must be separate from workspace and state")
			}
		}
	}
	if config.Personal && len(config.BuildRuntimes.available()) > 0 {
		return config, errors.New("dedicated build runtimes require isolated execution")
	}
	if err := config.BuildRuntimes.validate(config); err != nil {
		return config, err
	}
	if config.ReleaseMaintenance && config.HostOperations == nil {
		return config, errors.New("release maintenance requires private operator approvals")
	}
	if len(config.ReleaseCandidates) > 8 || (!config.ReleaseMaintenance && len(config.ReleaseCandidates) > 0) {
		return config, errors.New("configure at most eight locally reviewed release candidates")
	}
	seenReleases := map[string]bool{}
	for _, sha := range config.ReleaseCandidates {
		if !releaseSHA.MatchString(sha) || seenReleases[sha] {
			return config, errors.New("invalid or duplicate release candidate")
		}
		seenReleases[sha] = true
	}
	if config.HostOperations != nil {
		if err := config.HostOperations.validate(config.Workspace, config.State); err != nil {
			return config, err
		}
		if config.TailnetDashboard == nil || !config.HostOperations.TailnetApproval {
			return config, errors.New("host approvals require an explicitly enabled private Tailscale dashboard")
		}
	}
	return config, nil
}

func localToolPath(path string, directory bool) bool {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil || resolved != path {
		return false
	}
	info, err := os.Stat(path)
	if err != nil || info.Mode().Perm()&0022 != 0 {
		return false
	}
	owner := info.Sys().(*syscall.Stat_t).Uid
	if owner != 0 && owner != uint32(os.Getuid()) {
		return false
	}
	if directory {
		return info.IsDir()
	}
	return info.Mode().IsRegular() && unix.Access(path, unix.X_OK) == nil
}

func loadConfig(path string) (Config, error) {
	var config Config
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return config, err
	}
	file := os.NewFile(uintptr(fd), path)
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return config, err
	}
	if info.Mode().Perm()&0077 != 0 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Getuid() {
		return config, errors.New("configuration must be owned by the service user, mode 0600")
	}
	data, _, err := regular(file, 32<<10)
	if err != nil {
		return config, err
	}
	if err := unmarshalConfig(data, &config); err != nil {
		return config, err
	}
	return validateLayout(config)
}

func runMain(args []string) error {
	if len(args) != 0 {
		switch args[0] {
		case "__release-worker":
			if len(args) != 3 {
				return errors.New("invalid release worker invocation")
			}
			return releaseWorker(args[1], args[2])
		case "__sandbox":
			if len(args) != 2 {
				return errors.New("invalid sandbox invocation")
			}
			return launch(args[1])
		case "__terminal":
			return launchTerminal(args[1:])
		case "__pipeline":
			return pipelineChild(args[1:])
		case "__patch":
			return patchChild(args[1:])
		case "__inspect":
			return inspectChild(args[1:])
		case "__navigate":
			return navigationChild(args[1:])
		}
	}
	flags := flag.NewFlagSet("agentrelay", flag.ContinueOnError)
	configPath := flags.String("config", "", "Path to an owner-only AgentRelay configuration")
	port := flags.Int("port", 8771, "Loopback listening port")
	trial := flags.Bool("mcp-only", false, "Expose only /mcp and authentication metadata")
	printState := flags.Bool("print-state", false, "Validate configuration and print the private state path")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if *configPath == "" || *port < 1024 || *port > 65535 || os.Geteuid() == 0 {
		return errors.New("provide a private configuration and run as an unprivileged user")
	}
	config, err := loadConfig(*configPath)
	if err != nil {
		return err
	}
	if !*trial && (config.LocalDashboardPort == *port ||
		(config.TailnetDashboard != nil && config.TailnetDashboard.Port == *port)) {
		return errors.New("dashboard listeners require ports separate from MCP")
	}
	if config.Personal && (!*trial || *port == 8771) {
		return errors.New("personal service requires a dedicated MCP-only port")
	}
	auth, err := newAuth(config.Auth, *port)
	if err != nil {
		return err
	}
	if *printState {
		fmt.Println(config.State)
		return nil
	}
	manager, err := openManager(config)
	if err != nil {
		return err
	}
	defer manager.Close()
	listener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", *port))
	if err != nil {
		return err
	}
	defer listener.Close()
	type endpoint struct {
		listener net.Listener
		server   *http.Server
	}
	endpoints := []endpoint{{listener, newHTTPServer(gateway(manager, auth, *trial))}}
	if !*trial && config.LocalDashboardPort != 0 {
		dashboardListener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", config.LocalDashboardPort))
		if err != nil {
			return fmt.Errorf("listen for local dashboard: %w", err)
		}
		defer dashboardListener.Close()
		endpoints = append(endpoints, endpoint{dashboardListener, newHTTPServer(localDashboardGateway(manager, config.LocalDashboardPort))})
	}
	if !*trial && config.TailnetDashboard != nil {
		settings := *config.TailnetDashboard
		dashboardListener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", settings.Port))
		if err != nil {
			return fmt.Errorf("listen for Tailscale dashboard: %w", err)
		}
		defer dashboardListener.Close()
		endpoints = append(endpoints, endpoint{dashboardListener, newHTTPServer(tailnetDashboardGateway(manager, settings))})
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	serverErrors := make(chan error, len(endpoints))
	for _, service := range endpoints {
		log.Printf("AgentRelay listening on %s", service.listener.Addr())
		go func() { serverErrors <- service.server.Serve(service.listener) }()
	}
	select {
	case <-ctx.Done():
		err = nil
	case err = <-serverErrors:
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	for _, service := range endpoints {
		_ = service.server.Shutdown(shutdown)
	}
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

func newHTTPServer(handler http.Handler) *http.Server {
	return &http.Server{
		Handler: handler, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 20 * time.Second,
		WriteTimeout: 25 * time.Second, IdleTimeout: 40 * time.Second, MaxHeaderBytes: 32 << 10,
	}
}

func main() {
	unix.Umask(0077)
	if err := runMain(os.Args[1:]); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return
		}
		var status exitStatus
		if errors.As(err, &status) {
			os.Exit(int(status))
		}
		log.Print(err)
		os.Exit(1)
	}
}
