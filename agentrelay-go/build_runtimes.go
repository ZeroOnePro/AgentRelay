package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

// Local configuration only: callers cannot choose arbitrary mounts.
type BuildRuntimes struct {
	Node string `json:"node,omitempty"`
	Rust string `json:"rust,omitempty"`
	Java string `json:"java,omitempty"`
}

func (r *BuildRuntimes) validate(c Config) error {
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	// Only dedicated distributions inside this owner-controlled installation root.
	root := filepath.Join(home, ".local/share/agentrelay/toolchains")
	var artifacts []string
	if c.ArtifactRoot != "" {
		artifacts = append(artifacts, c.ArtifactRoot)
	}
	for _, policy := range c.Artifacts {
		artifacts = append(artifacts, policy.Directory)
	}
	return r.validateRoot(root, c.Workspace, c.State, c.Sources, artifacts...)
}

func (r *BuildRuntimes) validateRoot(root, work, state string, sources map[string]string, artifacts ...string) error {
	entries := []struct {
		name  string
		path  *string
		files []string
	}{
		{"node", &r.Node, []string{"bin/node", "bin/npm"}},
		{"rust", &r.Rust, []string{"bin/rustc", "bin/cargo"}},
		{"java", &r.Java, []string{"bin/java", "bin/javac"}},
	}
	used := []string{}
	for _, e := range entries {
		if *e.path == "" {
			continue
		}
		p, err := absolute(*e.path, "")
		if err != nil || filepath.Dir(p) != root || !localToolPath(root, true) || !localToolPath(p, true) {
			return fmt.Errorf("%s must be a canonical dedicated runtime under %s", e.name, root)
		}
		boundaries := append([]string{work, state}, artifacts...)
		for _, src := range sources {
			boundaries = append(boundaries, src)
		}
		boundaries = append(boundaries, used...)
		for _, other := range boundaries {
			if within(p, other) || within(other, p) {
				return errors.New("runtime overlaps private data or another mount")
			}
		}
		for _, file := range e.files {
			resolved, err := filepath.EvalSymlinks(filepath.Join(p, file))
			if err != nil || !within(resolved, p) || !localToolPath(resolved, false) {
				return fmt.Errorf("invalid %s runtime executable %s", e.name, file)
			}
		}
		// Refuse credential files and links escaping the distribution. Legitimate
		// npm relative links remain usable; absolute links do not survive relocation.
		if err := filepath.WalkDir(p, func(path string, d os.DirEntry, err error) error {
			if err != nil {
				return err
			}
			if path != p && restricted(d.Name()) && !(e.name == "node" && d.IsDir() && d.Name() == "node_modules") {
				rel, _ := filepath.Rel(p, path)
				return fmt.Errorf("restricted runtime path %q", rel)
			}
			if d.Type()&os.ModeSymlink != 0 {
				link, err := os.Readlink(path)
				if err != nil || filepath.IsAbs(link) {
					return errors.New("runtime contains absolute or invalid symlink")
				}
				actual, err := filepath.EvalSymlinks(path)
				if err != nil || !within(actual, p) {
					return errors.New("runtime symlink escapes distribution")
				}
				return nil
			}
			if !d.IsDir() && !d.Type().IsRegular() {
				return errors.New("runtime contains special file")
			}
			info, err := d.Info()
			if err != nil {
				return err
			}
			st := info.Sys().(*syscall.Stat_t)
			if info.Mode().Perm()&0022 != 0 || (st.Uid != 0 && st.Uid != uint32(os.Getuid())) || (!d.IsDir() && st.Nlink != 1) {
				return errors.New("runtime contains untrusted or hard-linked entry")
			}
			return nil
		}); err != nil {
			return fmt.Errorf("%s distribution rejected: %w", e.name, err)
		}
		*e.path = p
		used = append(used, p)
	}
	return nil
}

func (r BuildRuntimes) available() []string {
	out := []string{}
	if r.Node != "" {
		out = append(out, "node")
	}
	if r.Rust != "" {
		out = append(out, "rust")
	}
	if r.Java != "" {
		out = append(out, "java")
	}
	return out
}

func (r BuildRuntimes) sandboxArgs(goBuild bool) []string {
	var args []string
	paths := []string{}
	if r.Node != "" {
		args = append(args, "--ro-bind", r.Node, "/node-toolchain")
		paths = append(paths, "/node-toolchain/bin")
	}
	if r.Rust != "" {
		args = append(args, "--ro-bind", r.Rust, "/rust-toolchain", "--setenv", "CARGO_HOME", "/tmp/cargo-home", "--setenv", "CARGO_NET_OFFLINE", "true")
		// Ubuntu cc points through /etc/alternatives. Keep host /etc private.
		args = append(args, "--symlink", "/usr/bin/gcc", "/etc/alternatives/cc")
		paths = append(paths, "/rust-toolchain/bin")
	}
	if r.Java != "" {
		args = append(args, "--ro-bind", r.Java, "/java-toolchain", "--setenv", "JAVA_HOME", "/java-toolchain", "--setenv", "GRADLE_USER_HOME", "/tmp/gradle-home")
		paths = append(paths, "/java-toolchain/bin")
	}
	if goBuild {
		paths = append(paths, "/go-toolchain/bin")
	}
	paths = append(paths, "/usr/bin", "/bin")
	return append(args, "--setenv", "PATH", strings.Join(paths, ":"))
}
