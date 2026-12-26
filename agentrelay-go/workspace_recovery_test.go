package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// One deleted or replaced folder must not stop the server for every other
// project, and must stay refused itself.
func TestRecoverIsolatesUnavailableWorkspaces(t *testing.T) {
	dir := t.TempDir()
	cfg := Config{Workspace: filepath.Join(dir, "work"), State: filepath.Join(dir, "state"), Workers: 1}
	m, err := openManager(cfg)
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"healthy", "missing", "replaced"} {
		p, err := m.create(name, "", "test")
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(p.work, "a.txt"), []byte(name), 0600); err != nil {
			t.Fatal(err)
		}
	}
	queued := Job{ID: newID(), Status: "queued", CreatedAt: timestamp()}
	if err := m.projects["missing"].save(queued); err != nil {
		t.Fatal(err)
	}
	m.Close()
	if err := os.RemoveAll(filepath.Join(cfg.Workspace, "missing")); err != nil {
		t.Fatal(err)
	}
	// Keep the original directory alive so its inode cannot be reused.
	replaced := filepath.Join(cfg.Workspace, "replaced")
	if err := os.Rename(replaced, filepath.Join(dir, "original")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(replaced, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(replaced, "a.txt"), []byte("other"), 0600); err != nil {
		t.Fatal(err)
	}

	m, err = openManager(cfg)
	if err != nil {
		t.Fatalf("unavailable workspaces stopped the server: %v", err)
	}
	defer m.Close()
	read := func(name string) error {
		p, err := m.project(name)
		if err != nil {
			t.Fatal(err)
		}
		_, err = m.file(p, "a.txt", "", nil, "test")
		return err
	}
	if err := read("healthy"); err != nil {
		t.Fatalf("healthy workspace: %v", err)
	}
	for _, name := range []string{"missing", "replaced"} {
		if err := read(name); !errors.Is(err, errWorkspaceUnavailable) {
			t.Fatalf("%s workspace read: %v", name, err)
		}
		if _, err := m.status(m.projects[name]); !errors.Is(err, errWorkspaceUnavailable) {
			t.Fatalf("%s workspace status: %v", name, err)
		}
		if _, err := m.start(m.projects[name], newID(), "test", Settings{Cwd: ".", Argv: []string{"true"}, Limits: time.Second}); !errors.Is(err, errWorkspaceUnavailable) {
			t.Fatalf("%s workspace job: %v", name, err)
		}
	}
	records, err := m.projects["missing"].records(true)
	if err != nil || len(records) != 1 || records[0].Status != "interrupted" {
		t.Fatalf("unfinished job was not closed: %v %v", records, err)
	}
}
