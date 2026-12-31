package main

import "testing"

func TestTailnetDashboardEmbedOrigin(t *testing.T) {
	base := TailnetDashboardConfig{Port: 8773, Host: "box.example.ts.net:10443", UserLogin: "me@example.com"}
	if err := base.validate(); err != nil {
		t.Fatalf("no embed origin: %v", err)
	}
	for _, ok := range []string{"https://box.example.ts.net:12443"} {
		c := base
		c.EmbedOrigin = ok
		if err := c.validate(); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{"http://box.example.ts.net:12443", "https://evil.example.com:12443",
		"https://box.example.ts.net", "https://box.example.ts.net:12443/x", "https://u@box.example.ts.net:12443", "*"} {
		c := base
		c.EmbedOrigin = bad
		if err := c.validate(); err == nil {
			t.Errorf("%s accepted", bad)
		}
	}
}
