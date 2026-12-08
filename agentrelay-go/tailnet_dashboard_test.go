package main

import (
	"bytes"
	"image/png"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestTailnetDashboardAccess(t *testing.T) {
	cfg := TailnetDashboardConfig{Port: 8773, Host: "relay.example.ts.net:10443", UserLogin: "owner@example.invalid"}
	if err := cfg.validate(); err != nil {
		t.Fatal(err)
	}
	handler := tailnetDashboardGateway(nil, cfg)
	for _, test := range []struct {
		name, method, path string
		change             func(*http.Request)
		status             int
		body               string
	}{
		{"app shell", http.MethodGet, "/dashboard", nil, http.StatusOK, "data-tailnet-dashboard"},
		{"manifest", http.MethodGet, "/dashboard.webmanifest", nil, http.StatusOK, `"display": "standalone"`},
		{"home icon", http.MethodGet, "/dashboard-icon-180.png", nil, http.StatusOK, ""},
		{"MCP route absent", http.MethodPost, "/mcp", nil, http.StatusNotFound, ""},
		{"no identity", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.Header.Del("Tailscale-User-Login") }, http.StatusForbidden, ""},
		{"different identity", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.Header.Set("Tailscale-User-Login", "other@example.invalid") }, http.StatusForbidden, ""},
		{"multiple identities", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.Header.Add("Tailscale-User-Login", "other@example.invalid") }, http.StatusForbidden, ""},
		{"direct loopback request", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.Header.Del("X-Forwarded-Proto") }, http.StatusForbidden, ""},
		{"non-loopback proxy", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.RemoteAddr = "192.0.2.10:10000" }, http.StatusForbidden, ""},
		{"other host", http.MethodGet, "/dashboard/state", func(r *http.Request) { r.Host = "example.invalid" }, http.StatusForbidden, ""},
		{"cross-site log read", http.MethodGet, "/dashboard/job", func(r *http.Request) { r.Header.Set("Sec-Fetch-Site", "cross-site") }, http.StatusForbidden, ""},
	} {
		t.Run(test.name, func(t *testing.T) {
			req := httptest.NewRequest(test.method, "https://"+cfg.Host+test.path, nil)
			req.RemoteAddr = "127.0.0.1:19000"
			req.Header.Set("Tailscale-User-Login", cfg.UserLogin)
			req.Header.Set("X-Forwarded-Proto", "https")
			if test.change != nil {
				test.change(req)
			}
			rec := httptest.NewRecorder()
			handler.ServeHTTP(rec, req)
			if rec.Code != test.status || (test.body != "" && !strings.Contains(rec.Body.String(), test.body)) {
				t.Fatalf("unexpected dashboard response %d", rec.Code)
			}
			if test.path == "/dashboard-icon-180.png" {
				img, err := png.DecodeConfig(bytes.NewReader(rec.Body.Bytes()))
				if err != nil || img.Width != 180 || img.Height != 180 {
					t.Fatal("invalid Apple touch icon")
				}
			}
		})
	}
}
