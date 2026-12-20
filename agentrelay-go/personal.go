package main

import (
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// A personal instance must never share authentication with the main
// gateway, dashboards or other connectors. Every bearer token it holds is one
// of the owner's own clients (for example the private ChatGPT tunnel, the
// local Claude Desktop adapter, or a remote Claude connector), and each runs
// commands as the desktop user. A public HTTPS URL is optional: without it
// only local clients can reach the loopback listener.
func (c Config) validatePersonal() error {
	if !c.Personal {
		if len(c.PersonalProjects) > 0 {
			return errors.New("direct projects require personal mode")
		}
		return nil
	}
	if c.Auth.Mode != "bearer" || len(c.Auth.Tokens) == 0 || len(c.Auth.Tokens) > maxPersonalClients || c.Auth.Token != "" ||
		c.LocalDashboardPort != 0 || c.TailnetDashboard != nil || c.HostOperations != nil || len(c.ReadOnly) > 0 {
		return errors.New("personal mode requires a dedicated single-owner instance without a dashboard")
	}
	for label, value := range c.Auth.Tokens {
		if value == "" || !projectPattern.MatchString(label) {
			return errors.New("personal mode requires named bearer tokens")
		}
	}
	if c.Auth.PublicURL != "" {
		if _, err := httpsURL(c.Auth.PublicURL, true); err != nil {
			return err
		}
	}
	for id, leaf := range c.PersonalProjects {
		if !projectPattern.MatchString(id) || strings.ToLower(leaf) != id {
			return errors.New("invalid personal project basename")
		}
	}
	return nil
}

// maxPersonalClients bounds how many owner clients one personal instance serves.
const maxPersonalClients = 4

// personalClient reports whether a job's client is one of the personal
// instance's own bearer identities.
func (c Config) personalClient(label string) bool {
	_, ok := c.Auth.Tokens[label]
	return c.Personal && ok && label != ""
}

func personalRoot(root string) error {
	st, err := os.Lstat(root)
	real, e := filepath.EvalSymlinks(root)
	if err != nil || e != nil || real != root || !st.IsDir() || st.Mode().Perm()&0022 != 0 || int(st.Sys().(*syscall.Stat_t).Uid) != os.Getuid() {
		return errors.New("personal root must be canonical, owner-controlled and not group or world writable")
	}
	return nil
}

// personalRequest admits MCP POSTs and the GET probes a connector setup sends
// (GET /mcp and OAuth protected-resource discovery), never browser requests. The
// private ChatGPT tunnel forwards client certificate metadata, which is never
// used for authentication. A public personal instance also accepts the
// X-Forwarded-* headers its reverse proxy adds; the gateway still checks the
// exact Host. Rejections are logged by header name only.
func personalRequest(r *http.Request, public bool) bool {
	path := r.URL.EscapedPath()
	discovery := r.Method == http.MethodGet && (path == metadataPath || path == "/.well-known/oauth-protected-resource")
	if !discovery && (r.Method != http.MethodPost && r.Method != http.MethodGet || path != "/mcp") ||
		r.URL.RawQuery != "" || r.URL.ForceQuery {
		log.Print("Private endpoint rejected method or path")
		return false
	}
	for key := range r.Header {
		k := strings.ToLower(key)
		if k == "x-forwarded-client-cert" || public && (k == "x-forwarded-for" || k == "x-forwarded-proto" || k == "x-forwarded-host") {
			continue
		}
		if k == "origin" || k == "forwarded" || strings.HasPrefix(k, "x-forwarded-") || strings.HasPrefix(k, "sec-fetch-") {
			log.Printf("Private endpoint rejected header %q", k)
			return false
		}
	}
	return true
}

// Local personal jobs use the service user's normal toolchain and permissions.
// Keep the existing systemd job lifetime, cancellation and log controls.
func personalCommand(r sandboxRequest, duration time.Duration) (*exec.Cmd, error) {
	if os.Geteuid() == 0 || r.ReadOnly || !idPattern.MatchString(r.Job) {
		return nil, errors.New("invalid personal job")
	}
	if err := checkArgs(r.Argv); err != nil {
		return nil, err
	}
	if id, err := directoryIdentity(r.Workspace); err != nil || id != r.Identity {
		return nil, errors.New("workspace identity changed")
	}
	cwd := filepath.Join(r.Workspace, r.Cwd)
	real, err := filepath.EvalSymlinks(cwd)
	if err != nil || real != cwd || !within(real, r.Workspace) {
		return nil, errors.New("invalid working directory")
	}
	argv := r.Argv
	if r.Internal || r.Terminal {
		self, err := os.Executable()
		if err != nil {
			return nil, err
		}
		if r.Terminal {
			argv = append([]string{self, "__terminal"}, argv...)
		} else {
			if len(argv) != 3 || argv[0] != "/relay" || argv[1] != "__pipeline" {
				return nil, errors.New("unsupported personal helper")
			}
			argv = []string{self, "__pipeline", argv[2]}
		}
	}
	args := []string{"--user", "--scope", "--quiet", "--unit=" + scopeUnit(r.Job), "--property=RuntimeMaxSec=" + strconv.Itoa(int(duration/time.Second)+10), "--"}
	cmd := exec.Command("/usr/bin/systemd-run", append(args, argv...)...)
	cmd.Dir = cwd
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if r.Terminal {
		cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	}
	cmd.WaitDelay = time.Second
	return cmd, nil
}

// statusRecorder remembers the status a personal gateway response sent.
type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(code int) {
	r.status = code
	r.ResponseWriter.WriteHeader(code)
}

func (r *statusRecorder) Flush() {
	if f, ok := r.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

// personalAccessLine describes one request to a personal instance for its
// journal: method, path, Host, status and header names only. Header values,
// bodies and query strings are never logged, so credentials stay out of logs.
func personalAccessLine(r *http.Request, status int) string {
	names := make([]string, 0, len(r.Header))
	for key := range r.Header {
		names = append(names, strings.ToLower(key))
	}
	slices.Sort(names)
	return fmt.Sprintf("Personal request %s %s host=%q status=%d headers=%s",
		r.Method, r.URL.EscapedPath(), r.Host, status, strings.Join(names, ","))
}

func logPersonalRequest(r *http.Request, status int) {
	log.Print(personalAccessLine(r, status))
}
