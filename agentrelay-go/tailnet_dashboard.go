package main

import (
	"errors"
	"net"
	"net/http"
	"net/url"
	"strings"
)

type TailnetDashboardConfig struct {
	Port      int    `json:"backend_port"`
	Host      string `json:"https_host"`
	UserLogin string `json:"user_login"`
	// EmbedOrigin optionally lets one private page frame the dashboard,
	// for example a tailnet-only DevBoard at https://host.ts.net:12443.
	EmbedOrigin string `json:"embed_origin,omitempty"`
}

func (cfg TailnetDashboardConfig) validate() error {
	origin, err := url.Parse("https://" + cfg.Host)
	if err != nil || origin.Host != cfg.Host || origin.User != nil ||
		origin.Path != "" || origin.RawQuery != "" || origin.Fragment != "" ||
		!strings.HasSuffix(strings.ToLower(origin.Hostname()), ".ts.net") {
		return errors.New("configure the HTTPS host for the private Tailscale dashboard")
	}
	if cfg.EmbedOrigin != "" {
		embed, err := url.Parse(cfg.EmbedOrigin)
		if err != nil || embed.Scheme != "https" || embed.User != nil || embed.Port() == "" ||
			(embed.Path != "" && embed.Path != "/") || embed.RawQuery != "" || embed.Fragment != "" ||
			!strings.HasSuffix(strings.ToLower(embed.Hostname()), ".ts.net") ||
			cfg.EmbedOrigin != "https://"+embed.Host {
			return errors.New("embed_origin must be a private https://<host>.ts.net:<port> origin")
		}
	}
	if cfg.Port < 1024 || cfg.Port > 65535 || cfg.UserLogin == "" || strings.ContainsAny(cfg.UserLogin, " \t\r\n") {
		return errors.New("configure a local dashboard backend port and a Tailscale login")
	}
	return nil
}

// This handler is served only on its dedicated loopback port. The private
// Tailscale Serve route strips client-supplied identity headers before proxying.
func tailnetDashboardGateway(manager *Manager, cfg TailnetDashboardConfig) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		responseHeaders(w)
		peer, _, err := net.SplitHostPort(r.RemoteAddr)
		identity := r.Header.Values("Tailscale-User-Login")
		scheme := r.Header.Values("X-Forwarded-Proto")
		if err != nil || !net.ParseIP(peer).IsLoopback() ||
			!strings.EqualFold(r.Host, cfg.Host) || len(scheme) != 1 || scheme[0] != "https" ||
			len(identity) != 1 || identity[0] != cfg.UserLogin {
			http.Error(w, "허용된 Tailscale 계정으로 대시보드를 열어 주세요.", http.StatusForbidden)
			return
		}
		origins := r.Header.Values("Origin")
		if len(origins) > 1 || (len(origins) == 1 && origins[0] != "https://"+cfg.Host) ||
			crossSiteDashboardRequest(r) {
			http.Error(w, "다른 출처에서 대시보드에 접근할 수 없습니다.", http.StatusForbidden)
			return
		}
		if strings.HasPrefix(r.URL.EscapedPath(), "/dashboard/host-") {
			hostDashboard(w, r, manager, "https://"+cfg.Host, "tailnet:"+identity[0])
			return
		}
		if r.Method != http.MethodGet {
			http.NotFound(w, r)
			return
		}
		if r.URL.EscapedPath() == "/" {
			http.Redirect(w, r, "/dashboard", http.StatusSeeOther)
			return
		}
		serveDashboard(w, r, manager, dashboardTailnet)
	})
}
