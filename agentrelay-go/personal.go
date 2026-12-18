package main

import (
	"errors"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// A personal instance must never share authentication with the main
// gateway, dashboards or other connectors. It serves exactly one bearer
// identity. A public HTTPS URL is optional: without it only a local tunnel
// client can reach the loopback listener; with it, the owner has chosen to
// let one remote connector (for example Claude over Tailscale Funnel) run
// commands as the desktop user.
func (c Config) validatePersonal() error {
	if !c.Personal {
		return nil
	}
	if c.Auth.Mode != "bearer" || len(c.Auth.Tokens) != 1 || c.Auth.Token != "" || c.personalIdentity() == "" ||
		c.LocalDashboardPort != 0 || c.TailnetDashboard != nil || c.HostOperations != nil || len(c.ReadOnly) > 0 {
		return errors.New("personal mode requires a dedicated single-identity instance without a dashboard")
	}
	if c.Auth.PublicURL != "" {
		if _, err := httpsURL(c.Auth.PublicURL, true); err != nil {
			return err
		}
	}
	return nil
}

// personalIdentity is the label of the one bearer token of a personal instance.
func (c Config) personalIdentity() string {
	if len(c.Auth.Tokens) != 1 {
		return ""
	}
	for label, value := range c.Auth.Tokens {
		if value != "" && projectPattern.MatchString(label) {
			return label
		}
	}
	return ""
}

// personalRequest admits only plain MCP POSTs, never browser requests. A
// public personal instance also accepts the X-Forwarded-* headers its
// reverse proxy adds; the gateway still checks the exact Host.
func personalRequest(r *http.Request, public bool) bool {
	if r.Method != http.MethodPost || r.URL.EscapedPath() != "/mcp" || r.URL.RawQuery != "" || r.URL.ForceQuery {
		return false
	}
	for key := range r.Header {
		k := strings.ToLower(key)
		if public && (k == "x-forwarded-for" || k == "x-forwarded-proto" || k == "x-forwarded-host") {
			continue
		}
		if k == "origin" || k == "forwarded" || strings.HasPrefix(k, "x-forwarded-") || strings.HasPrefix(k, "sec-fetch-") {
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
