package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

// Only the local configuration selects the project, directory and filename policy.
type ArtifactPolicy struct {
	Directory string `json:"directory"`
	Pattern   string `json:"pattern"`
}

var artifactLeaf = regexp.MustCompile(`(?i)^[a-z0-9][a-z0-9_.-]{0,150}\.(ipa|apk|aab|aar|jar|war|zip|tar|gz|tgz|bz2|xz|zst|whl|wasm|json|jsonl|csv|tsv|txt|log|md|xml|yaml|yml|toml|patch|diff|pdf|png|jpg|jpeg|webp|gif|mp4|webm|wav|mp3|woff2|ttf|bin|deb|rpm|dmg|msix|html|css|js|map|sql|parquet)$`)

func (a ArtifactPolicy) allows(name string) bool {
	ok, err := regexp.MatchString("^(?:"+a.Pattern+")$", name)
	return err == nil && ok && artifactLeaf.MatchString(name) && !restricted(name) && !reservedLeaf(name)
}

func artifactFile(dir *os.File, name string) (*os.File, error) {
	f, err := openInside(dir, name, unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return nil, err
	}
	i, err := f.Stat()
	if err != nil || !i.Mode().IsRegular() || i.Sys().(*syscall.Stat_t).Nlink != 1 || i.Size() > maxWorkspace {
		f.Close()
		return nil, errors.New("invalid artifact")
	}
	return f, nil
}

func (a ArtifactPolicy) mounts(cmd []string) ([]string, []*os.File, error) {
	dir, err := openDirectory(a.Directory)
	if err != nil {
		return nil, nil, err
	}
	defer dir.Close()
	names, err := dir.Readdirnames(-1)
	if err != nil {
		return nil, nil, err
	}
	// Prefer newest entries when the input set exceeds the per-job descriptor budget.
	times := map[string]int64{}
	for _, n := range names {
		if a.allows(n) {
			if st, e := os.Lstat(filepath.Join(a.Directory, n)); e == nil && st.Mode().IsRegular() {
				times[n] = st.ModTime().UnixNano()
			}
		}
	}
	sort.Slice(names, func(i, j int) bool {
		if times[names[i]] == times[names[j]] {
			return names[i] < names[j]
		}
		return times[names[i]] > times[names[j]]
	})
	var files []*os.File
	for _, name := range names {
		if _, ok := times[name]; !ok {
			continue
		}
		if len(files) >= 128 {
			break
		}
		f, err := artifactFile(dir, name)
		if err != nil {
			continue
		}
		files = append(files, f)
		if _, err = unix.FcntlInt(f.Fd(), unix.F_SETFD, 0); err != nil {
			return nil, files, err
		}
		cmd = append(cmd, "--ro-bind-fd", strconv.Itoa(int(f.Fd())), "/artifacts/"+name)
	}
	return cmd, files, nil
}

func (a ArtifactPolicy) export(ctx context.Context, p *Project, args []string) error {
	if p.readOnly || len(args) != 3 || !a.allows(args[1]) || !idSHA.MatchString(args[2]) {
		return errors.New("expected agentrelay-export NAME SHA256 for an allowed artifact")
	}
	dir, err := openDirectory(p.work)
	if err != nil {
		return err
	}
	defer dir.Close()
	var st unix.Stat_t
	if unix.Fstat(int(dir.Fd()), &st) != nil || (identity{Device: st.Dev, Inode: st.Ino}) != p.identity {
		return errors.New("workspace identity changed")
	}
	src, err := artifactFile(dir, args[1])
	if err != nil {
		return err
	}
	defer src.Close()
	tmp, err := os.CreateTemp(a.Directory, ".relay-*.partial")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	defer tmp.Close()
	h := sha256.New()
	w := io.MultiWriter(tmp, h)
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		_, err = io.CopyN(w, src, 4<<20)
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
	}
	if fmt.Sprintf("%x", h.Sum(nil)) != args[2] {
		return errors.New("artifact digest mismatch")
	}
	if err = tmp.Sync(); err != nil {
		return err
	}
	if err = tmp.Close(); err != nil {
		return err
	}
	if err = ctx.Err(); err != nil {
		return err
	}
	// Atomic publication without replacing a previous build, even on DrvFS.
	return os.Link(tmp.Name(), filepath.Join(a.Directory, args[1]))
}

var idSHA = regexp.MustCompile(`^[0-9a-f]{64}$`)

// An explicit project policy overrides the shared default. Never mount the parent.
func (c Config) artifactPolicy(name string) (ArtifactPolicy, bool) {
	if a, ok := c.Artifacts[name]; ok {
		return a, true
	}
	if c.ArtifactRoot == "" || !projectPattern.MatchString(name) || reservedLeaf(name) {
		return ArtifactPolicy{}, false
	}
	return ArtifactPolicy{Directory: filepath.Join(c.ArtifactRoot, name), Pattern: ".+"}, true
}

var deviceName = regexp.MustCompile(`(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])([.]|$)`)

func reservedLeaf(name string) bool { return deviceName.MatchString(name) }

func (a ArtifactPolicy) prepare() error {
	if err := os.Mkdir(a.Directory, 0700); err != nil && !os.IsExist(err) {
		return err
	}
	real, err := filepath.EvalSymlinks(a.Directory)
	if err != nil || real != a.Directory {
		return errors.New("unsafe artifact directory")
	}
	st, err := os.Lstat(real)
	if err != nil || !st.IsDir() {
		return errors.New("artifact directory unavailable")
	}
	return nil
}
