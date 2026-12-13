package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestArtifactTransfer(t *testing.T) {
	a := ArtifactPolicy{Directory: t.TempDir(), Pattern: `Demo_Test[0-9]+[.](ipa|verification[.]json)`}
	p := &Project{work: t.TempDir()}
	var err error
	p.identity, err = directoryIdentity(p.work)
	if err != nil {
		t.Fatal(err)
	}
	name := "Demo_Test1.ipa"
	path := filepath.Join(p.work, name)
	data := []byte("test artifact")
	if err = os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
	args := []string{"agentrelay-export", name, fmt.Sprintf("%x", sha256.Sum256(data))}
	ctx := context.Background()
	for _, s := range []string{"../" + name, "other.ipa", "Demo_Test1.exe", "Demo_Test1.ipa:stream", "/tmp/" + name} {
		if a.allows(s) {
			t.Fatal(s)
		}
	}
	if a.export(ctx, p, []string{args[0], name, strings.Repeat("0", 64)}) == nil {
		t.Fatal("wrong digest")
	}
	p.readOnly = true
	if a.export(ctx, p, args) == nil {
		t.Fatal("read-only")
	}
	p.readOnly = false
	if err = a.export(ctx, p, args); err != nil {
		t.Fatal(err)
	}
	if a.export(ctx, p, args) == nil {
		t.Fatal("overwrite")
	}
	if err = os.Symlink(path, filepath.Join(p.work, "Demo_Test2.ipa")); err != nil {
		t.Fatal(err)
	}
	if a.export(ctx, p, []string{args[0], "Demo_Test2.ipa", args[2]}) == nil {
		t.Fatal("symlink")
	}
	entries, err := os.ReadDir(a.Directory)
	if err != nil || len(entries) != 1 {
		t.Fatal(entries, err)
	}
	cmd, files, err := a.mounts(nil)
	for _, f := range files {
		defer f.Close()
	}
	if err != nil || len(files) != 1 || cmd[0] != "--ro-bind-fd" || cmd[2] != "/artifacts/"+name {
		t.Fatal(cmd, err)
	}
}

func TestGeneralDevelopment(t *testing.T) {
	c := Config{ArtifactRoot: t.TempDir()}
	for _, name := range []string{"app", "new-project", "client_3"} {
		a, ok := c.artifactPolicy(name)
		if !ok || a.Directory != filepath.Join(c.ArtifactRoot, name) || a.prepare() != nil {
			t.Fatal(name)
		}
		for _, file := range []string{"app-debug.apk", "report.json", "my.lib-1.2.tar.gz", "build.zip", "results.csv", "project.patch"} {
			if !a.allows(file) {
				t.Fatal(file)
			}
		}
		for _, file := range []string{"../x.zip", "token.key", "secret.json", "con.txt", "aux.zip", "x.lnk", "x.exe", ".env.json", "x:stream.txt"} {
			if a.allows(file) {
				t.Fatal(file)
			}
		}
	}
	for _, bad := range []string{"../a", "nul", "a/b"} {
		if _, ok := c.artifactPolicy(bad); ok {
			t.Fatal(bad)
		}
	}
	if err := os.Symlink(t.TempDir(), filepath.Join(c.ArtifactRoot, "redirect")); err != nil {
		t.Fatal(err)
	}
	a, _ := c.artifactPolicy("redirect")
	if a.prepare() == nil {
		t.Fatal("directory symlink")
	}
}
