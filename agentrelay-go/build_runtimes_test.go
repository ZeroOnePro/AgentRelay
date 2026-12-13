package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBuildRuntimeBoundaries(t *testing.T) {
	root := t.TempDir()
	real, err := filepath.EvalSymlinks(root)
	if err != nil {
		t.Fatal(err)
	}
	root = real
	node := filepath.Join(root, "node-v24")
	if err := os.MkdirAll(filepath.Join(node, "bin"), 0700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"node", "npm"} {
		if err := os.WriteFile(filepath.Join(node, "bin", name), []byte("#!/bin/sh\n"), 0700); err != nil {
			t.Fatal(err)
		}
	}
	r := BuildRuntimes{Node: node}
	work, state := filepath.Join(root, "work"), filepath.Join(root, "state")
	if err := r.validateRoot(root, work, state, nil); err != nil {
		t.Fatal(err)
	}
	args := strings.Join(r.sandboxArgs(true), " ")
	if !strings.Contains(args, "--ro-bind "+node+" /node-toolchain") || !strings.Contains(args, "/node-toolchain/bin:/go-toolchain/bin:/usr/bin:/bin") {
		t.Fatal(args)
	}
	if err := r.validateRoot(root, node, state, nil); err == nil {
		t.Fatal("work overlap accepted")
	}
	if err := r.validateRoot(root, work, state, map[string]string{"source": node}); err == nil {
		t.Fatal("source overlap accepted")
	}
	if err := r.validateRoot(root, work, state, nil, filepath.Join(node, "artifacts")); err == nil {
		t.Fatal("artifact overlap accepted")
	}
	linked := filepath.Join(node, "linked")
	if err := os.Link(filepath.Join(node, "bin", "node"), linked); err != nil {
		t.Fatal(err)
	}
	if err := r.validateRoot(root, work, state, nil); err == nil {
		t.Fatal("hard link accepted")
	}
	if err := os.Remove(linked); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("/etc/passwd", filepath.Join(node, "escape")); err != nil {
		t.Fatal(err)
	}
	if err := r.validateRoot(root, work, state, nil); err == nil {
		t.Fatal("escaping link accepted")
	}
	if err := os.Remove(filepath.Join(node, "escape")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(node, ".env"), []byte("fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := r.validateRoot(root, work, state, nil); err == nil {
		t.Fatal("credential accepted")
	}
}
