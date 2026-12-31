package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const scope = "agentrelay:develop"
const metadataPath = "/.well-known/oauth-protected-resource/mcp"

var bearerPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{43,128}$`)
var identityClient = directHTTPS(4 * time.Second)

type AuthConfig struct {
	Mode          string            `json:"mode"`
	Token         string            `json:"token"`
	Tokens        map[string]string `json:"tokens"`
	PublicURL     string            `json:"public_url"`
	Issuer        string            `json:"issuer"`
	Resource      string            `json:"resource"`
	Introspection string            `json:"introspection_url"`
	ClientID      string            `json:"introspection_client_id"`
	ClientSecret  string            `json:"introspection_client_secret"`
	Subject       string            `json:"subject"`
}

type verifier struct {
	config  AuthConfig
	tokens  map[string][32]byte
	local   []string
	hosts   []string
	origins []string
}

func unmarshalConfig(data []byte, config *Config) error {
	if json.Unmarshal(data, config) != nil {
		return errors.New("invalid JSON configuration")
	}
	return nil
}

func httpsURL(raw string, resource bool) (*url.URL, error) {
	value, err := url.Parse(raw)
	if err != nil || value.Scheme != "https" || value.Hostname() == "" || value.User != nil ||
		value.Fragment != "" || value.Opaque != "" ||
		(resource && (value.EscapedPath() != "/mcp" || value.RawQuery != "" || value.ForceQuery)) {
		return nil, errors.New("expected an HTTPS URL with valid host and endpoint")
	}
	return value, nil
}

func newAuth(config AuthConfig, port int) (*verifier, error) {
	loopback := []string{fmt.Sprintf("127.0.0.1:%d", port), fmt.Sprintf("localhost:%d", port)}
	v := &verifier{config: config, local: loopback, hosts: slices.Clone(loopback),
		origins: []string{"http://" + loopback[0], "http://" + loopback[1]}}
	public := config.PublicURL
	switch config.Mode {
	case "bearer":
		values := config.Tokens
		if values == nil {
			values = map[string]string{"fixed-connector": config.Token}
		}
		if len(values) == 0 || len(values) > 8 {
			return nil, errors.New("configure 1–8 dedicated bearer identities")
		}
		v.tokens = make(map[string][32]byte)
		seen := make(map[[32]byte]bool)
		for label, value := range values {
			digest := sha256.Sum256([]byte(value))
			if !projectPattern.MatchString(label) || !bearerPattern.MatchString(value) || seen[digest] {
				return nil, errors.New("configure distinct random bearer tokens of at least 32 bytes")
			}
			seen[digest] = true
			v.tokens[label] = digest
		}
	case "oauth":
		if _, err := httpsURL(config.Issuer, false); err != nil {
			return nil, err
		}
		if _, err := httpsURL(config.Introspection, false); err != nil {
			return nil, err
		}
		if config.ClientID == "" || config.ClientSecret == "" || config.Subject == "" {
			return nil, errors.New("configure OAuth introspection and exact owner subject")
		}
		public = config.Resource
		if public == "" {
			return nil, errors.New("OAuth connector resource is required")
		}
	default:
		return nil, errors.New("configure OAuth or dedicated bearer authentication")
	}
	if public != "" {
		value, err := httpsURL(public, true)
		if err != nil {
			return nil, err
		}
		v.hosts = append(v.hosts, strings.ToLower(value.Host))
		v.origins = append(v.origins, "https://"+value.Host)
	}
	v.config.Token, v.config.Tokens = "", nil
	return v, nil
}

func (v *verifier) authenticate(r *http.Request) string {
	headers := r.Header.Values("Authorization")
	if len(headers) != 1 {
		return ""
	}
	scheme, token, present := strings.Cut(headers[0], " ")
	if !present || !strings.EqualFold(scheme, "Bearer") || len(token) == 0 || len(token) > 4096 ||
		strings.ContainsAny(token, " \r\n\t,") {
		return ""
	}
	if v.config.Mode == "bearer" {
		hash := sha256.Sum256([]byte(token))
		actor := ""
		for label, candidate := range v.tokens {
			if subtle.ConstantTimeCompare(candidate[:], hash[:]) == 1 {
				actor = label
			}
		}
		return actor
	}
	return v.introspect(r.Context(), token)
}

func (v *verifier) introspect(ctx context.Context, token string) string {
	settings := v.config
	form := url.Values{"token": {token}}.Encode()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, settings.Introspection, strings.NewReader(form))
	if err != nil {
		return ""
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.SetBasicAuth(settings.ClientID, settings.ClientSecret)
	resp, err := identityClient.Do(req)
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	const maximum = 64 << 10
	if resp.StatusCode != http.StatusOK {
		return ""
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maximum+1))
	var result struct {
		Active   bool            `json:"active"`
		Subject  string          `json:"sub"`
		Scope    string          `json:"scope"`
		Actor    string          `json:"client_id"`
		Audience json.RawMessage `json:"aud"`
		Expiry   int64           `json:"exp"`
	}
	if err != nil || len(raw) > maximum || json.Unmarshal(raw, &result) != nil || !result.Active ||
		result.Subject != settings.Subject || result.Expiry <= time.Now().Unix() ||
		len(result.Actor) == 0 || len(result.Actor) > 256 || !slices.Contains(strings.Fields(result.Scope), scope) {
		return ""
	}
	var aud string
	var audiences []string
	audOK := json.Unmarshal(result.Audience, &aud) == nil && aud == settings.Resource
	listOK := json.Unmarshal(result.Audience, &audiences) == nil && slices.Contains(audiences, settings.Resource)
	if !audOK && !listOK {
		return ""
	}
	return result.Actor
}

func (v *verifier) unauthorized(w http.ResponseWriter) {
	challenge := `Bearer realm="AgentRelay"`
	if v.config.Mode == "oauth" {
		target, _ := url.Parse(v.config.Resource)
		target.Path = metadataPath
		challenge += `, resource_metadata="` + target.String() + `", scope="` + scope + `"`
	}
	w.Header().Set("WWW-Authenticate", challenge)
	http.Error(w, "Authentication required", http.StatusUnauthorized)
}

type actorKey struct{}

func actor(ctx context.Context) string {
	name, _ := ctx.Value(actorKey{}).(string)
	return name
}

//go:embed dashboard.html dashboard.css dashboard.js dashboard.webmanifest dashboard-icon-180.png dashboard-icon-192.png dashboard-icon-512.png
var dashboardFiles embed.FS

func gateway(manager *Manager, auth *verifier, mcpOnly bool) http.Handler {
	server := newMCP(manager)
	// The gateway validates the exact Host and Origin before dispatch. The SDK's
	// loopback-only fallback would otherwise reject the locally configured tunnel host.
	stream := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{
			Stateless: true, JSONResponse: true, DisableLocalhostProtection: len(auth.hosts) > len(auth.local),
		})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if manager.config.Personal {
			recorder := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
			defer func() { logPersonalRequest(r, recorder.status) }()
			w = recorder
		}
		responseHeaders(w)
		if manager.config.Personal && !personalRequest(r, manager.config.Auth.PublicURL != "") {
			http.Error(w, "Private endpoint", http.StatusForbidden)
			return
		}
		host := strings.ToLower(r.Host)
		if !slices.Contains(auth.hosts, host) {
			http.Error(w, "Host rejected", http.StatusForbidden)
			return
		}
		origins := r.Header.Values("Origin")
		if len(origins) != 0 && (len(origins) != 1 || !slices.Contains(auth.origins, origins[0])) {
			http.Error(w, "Origin rejected", http.StatusForbidden)
			return
		}
		switch r.URL.EscapedPath() {
		case metadataPath, "/.well-known/oauth-protected-resource":
			if auth.config.Mode != "oauth" || r.Method != http.MethodGet {
				http.NotFound(w, r)
				return
			}
			sendJSON(w, map[string]any{"resource": auth.config.Resource,
				"authorization_servers": []string{auth.config.Issuer},
				"scopes_supported":      []string{scope}, "bearer_methods_supported": []string{"header"}})
		case "/mcp":
			if r.URL.RawQuery != "" || r.URL.ForceQuery {
				http.Error(w, "Query parameters are disabled", http.StatusBadRequest)
				return
			}
			label := auth.authenticate(r)
			if label == "" {
				auth.unauthorized(w)
				return
			}
			r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
			stream.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), actorKey{}, label)))
		default:
			if mcpOnly || !slices.Contains(auth.local, host) || r.Method != http.MethodGet {
				http.NotFound(w, r)
				return
			}
			dashboard(w, r, manager, auth)
		}
	})
}

func responseHeaders(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "no-referrer")
}

// This handler is attached only to a separate TCP listener bound to 127.0.0.1.
func localDashboardGateway(manager *Manager, port int) http.Handler {
	ipHost, nameHost := fmt.Sprintf("127.0.0.1:%d", port), fmt.Sprintf("localhost:%d", port)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		responseHeaders(w)
		host := strings.ToLower(r.Host)
		peer, _, err := net.SplitHostPort(r.RemoteAddr)
		if err != nil || !net.ParseIP(peer).IsLoopback() || (host != ipHost && host != nameHost) ||
			r.Header.Get("Forwarded") != "" || r.Header.Get("X-Forwarded-For") != "" ||
			r.Header.Get("X-Forwarded-Host") != "" || r.Header.Get("X-Forwarded-Proto") != "" {
			http.Error(w, "Local dashboard access rejected", http.StatusForbidden)
			return
		}
		origins := r.Header.Values("Origin")
		if len(origins) > 1 || (len(origins) == 1 && origins[0] != "http://"+host) {
			http.Error(w, "Origin rejected", http.StatusForbidden)
			return
		}
		path := r.URL.EscapedPath()
		if strings.HasPrefix(path, "/dashboard/host-") {
			http.NotFound(w, r)
			return
		}
		if r.Method != http.MethodGet {
			http.NotFound(w, r)
			return
		}
		if crossSiteDashboardRequest(r) {
			http.Error(w, "Cross-origin dashboard access rejected", http.StatusForbidden)
			return
		}
		if path == "/" {
			http.Redirect(w, r, "/dashboard", http.StatusSeeOther)
			return
		}
		serveDashboard(w, r, manager, dashboardLocal)
	})
}

func crossSiteDashboardRequest(r *http.Request) bool {
	site := r.Header.Get("Sec-Fetch-Site")
	path := r.URL.EscapedPath()
	return path != "/" && path != "/dashboard" && site != "" && site != "none" && site != "same-origin"
}

func sendJSON(w http.ResponseWriter, result any) {
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(result)
}

const dashboardLogPageSize = 16 << 10

type dashboardLogPage struct {
	Job
	Chunk      []byte `json:"chunk"`
	NextOffset int64  `json:"next_offset"`
	HasMore    bool   `json:"has_more"`
}

func dashboardJobLog(w http.ResponseWriter, r *http.Request, manager *Manager) {
	query := r.URL.Query()
	var offset int64
	var err error
	if raw := query.Get("offset"); raw != "" {
		offset, err = strconv.ParseInt(raw, 10, 64)
	}
	name, id := query.Get("project"), query.Get("id")
	if err != nil || offset < 0 || offset > maxLog || !projectPattern.MatchString(name) || !idPattern.MatchString(id) {
		http.Error(w, "Invalid project, job or log offset", http.StatusBadRequest)
		return
	}
	project, err := manager.project(name)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	page, chunk, err := project.readJobPage(id, offset, dashboardLogPageSize)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	sendJSON(w, dashboardLogPage{
		Job: page.Job, Chunk: chunk, NextOffset: page.NextOffset,
		HasMore: len(chunk) == dashboardLogPageSize && page.NextOffset < maxLog,
	})
}

func dashboard(w http.ResponseWriter, r *http.Request, manager *Manager, auth *verifier) {
	path := r.URL.EscapedPath()
	if (path == "/dashboard/state" || path == "/dashboard/job") && auth.authenticate(r) == "" {
		dashboardCSP(w)
		auth.unauthorized(w)
		return
	}
	serveDashboard(w, r, manager, dashboardAuthenticated)
}

func dashboardCSP(w http.ResponseWriter) {
	w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
}

type dashboardAccess string

const (
	dashboardAuthenticated dashboardAccess = ""
	dashboardLocal         dashboardAccess = "local"
	dashboardTailnet       dashboardAccess = "tailnet"
)

func serveDashboard(w http.ResponseWriter, r *http.Request, manager *Manager, access dashboardAccess) {
	dashboardCSP(w)
	if access == dashboardTailnet {
		csp := w.Header().Get("Content-Security-Policy") + "; manifest-src 'self'; img-src 'self'"
		if t := tailnetEmbed(manager); t != "" {
			csp = strings.Replace(csp, "frame-ancestors 'none'", "frame-ancestors 'self' "+t, 1)
		}
		w.Header().Set("Content-Security-Policy", csp)
	}
	var file, content string
	switch r.URL.EscapedPath() {
	case "/dashboard":
		file, content = "dashboard.html", "text/html; charset=utf-8"
	case "/dashboard.js":
		file, content = "dashboard.js", "text/javascript; charset=utf-8"
	case "/dashboard.css":
		file, content = "dashboard.css", "text/css; charset=utf-8"
	case "/dashboard.webmanifest", "/dashboard-icon-180.png", "/dashboard-icon-192.png", "/dashboard-icon-512.png":
		if access != dashboardTailnet {
			http.NotFound(w, r)
			return
		}
		file, content = strings.TrimPrefix(r.URL.EscapedPath(), "/"), "image/png"
		if file == "dashboard.webmanifest" {
			content = "application/manifest+json"
		}
	case "/dashboard/job":
		dashboardJobLog(w, r, manager)
		return
	case "/dashboard/state":
		name := r.URL.Query().Get("project")
		if name == "" {
			projects, _ := manager.names()
			sendJSON(w, map[string]any{"projects": projects})
			return
		}
		p, err := manager.project(name)
		if err == nil {
			if state, err := manager.status(p); err == nil {
				sendJSON(w, state)
				return
			}
		}
		http.NotFound(w, r)
		return
	default:
		http.NotFound(w, r)
		return
	}
	data, _ := dashboardFiles.ReadFile(file)
	if file == "dashboard.html" {
		if access != dashboardAuthenticated {
			data = bytes.Replace(data, []byte("<body>"), []byte("<body data-"+string(access)+"-dashboard>"), 1)
			data = bytes.Replace(data, []byte(`<form id="connect">`), []byte(`<form id="connect" hidden>`), 1)
			if access == dashboardTailnet {
				const install = `<link rel="manifest" href="/dashboard.webmanifest">
<link rel="apple-touch-icon" href="/dashboard-icon-180.png">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
</head>`
				data = bytes.Replace(data, []byte("</head>"), []byte(install), 1)
			}
		} else if port := manager.config.LocalDashboardPort; port != 0 {
			link := fmt.Sprintf(`<p><a href="http://127.0.0.1:%d/dashboard">이 PC의 대시보드 열기</a></p>`, port)
			data = bytes.Replace(data, []byte("</form>"), []byte("</form>"+link), 1)
		}
	}
	w.Header().Set("Content-Type", content)
	_, _ = w.Write(data)
}

// tailnetEmbed returns the one private origin allowed to frame the tailnet dashboard, if any.
func tailnetEmbed(manager *Manager) string {
	if manager == nil || manager.config.TailnetDashboard == nil {
		return ""
	}
	return manager.config.TailnetDashboard.EmbedOrigin
}
