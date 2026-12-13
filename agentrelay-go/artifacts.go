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
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

// Only the local configuration selects the project, directory and filename policy.
type ArtifactPolicy struct {
	Directory string `json:"directory"`
	Pattern   string `json:"pattern"`
}

var artifactLeaf = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,125}\.(ipa|verification\.json)$`)

func (a ArtifactPolicy) allows(name string) bool {
	ok, err := regexp.MatchString("^(?:"+a.Pattern+")$", name)
	return err == nil && ok && artifactLeaf.MatchString(name)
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
	var files []*os.File
	for _, name := range names {
		if !a.allows(name) {
			continue
		}
		if len(files) >= 128 {
			return nil, files, errors.New("too many artifact inputs")
		}
		f, err := artifactFile(dir, name)
		if err != nil {
			return nil, files, err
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
