package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

const (
	maxText      = 256 << 10
	maxLog       = 512 << 10
	maxWorkspace = 2 << 30
	maxEntries   = 120000
)

func newID() string {
	var id [16]byte
	if _, err := rand.Read(id[:]); err != nil {
		panic(err)
	}
	return hex.EncodeToString(id[:])
}

func digest(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func restricted(name string) bool {
	name = strings.ToLower(name)
	switch name {
	case ".git", ".ssh", ".aws", ".gnupg", ".config", ".docker", ".kube", ".npmrc",
		".netrc", ".pypirc", ".git-credentials", ".gitconfig", ".venv", "node_modules":
		return true
	}
	switch filepath.Ext(name) {
	case ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore":
		return true
	}
	for _, prefix := range []string{".env", "id_rsa", "id_ed25519"} {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	for _, word := range []string{"credential", "secret", "service-account"} {
		if strings.Contains(name, word) {
			return true
		}
	}
	return false
}

func projectPath(path string) (string, error) {
	if path == "" || len(path) > 1024 || strings.ContainsAny(path, "\\\x00") || filepath.IsAbs(path) {
		return "", errors.New("use a relative project path")
	}
	for _, part := range strings.Split(path, "/") {
		if part == ".." {
			return "", errors.New("use a relative project path")
		}
	}
	return filepath.Clean(path), nil
}

func openDirectory(path string) (*os.File, error) {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), path), nil
}

// openInside never follows a symlink, magic link or mount below the root.
func openInside(root *os.File, path string, flags int) (*os.File, error) {
	fd, err := unix.Openat2(int(root.Fd()), path, &unix.OpenHow{
		Flags:   uint64(flags | unix.O_CLOEXEC),
		Resolve: unix.RESOLVE_BENEATH | unix.RESOLVE_NO_SYMLINKS | unix.RESOLVE_NO_MAGICLINKS | unix.RESOLVE_NO_XDEV,
	})
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(fd), path), nil
}

func regular(file *os.File, limit int64) ([]byte, os.FileMode, error) {
	info, err := file.Stat()
	if err != nil {
		return nil, 0, err
	}
	if !info.Mode().IsRegular() || info.Size() > limit || info.Sys().(*syscall.Stat_t).Nlink != 1 {
		return nil, 0, errors.New("expected a bounded regular file without hardlinks")
	}
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if int64(len(data)) > limit {
		return nil, 0, errors.New("file exceeds limit")
	}
	return data, info.Mode(), err
}

func readIn(root *os.File, path string, limit int64) ([]byte, os.FileMode, error) {
	file, err := openInside(root, path, unix.O_RDONLY|unix.O_NONBLOCK)
	if err != nil {
		return nil, 0, err
	}
	defer file.Close()
	return regular(file, limit)
}

func replaceIn(parent *os.File, name string, content []byte, mode uint32) error {
	temp := ".agentrelay-write-" + newID()
	fd, err := unix.Openat(int(parent.Fd()), temp, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_CLOEXEC, mode)
	if err != nil {
		return err
	}
	defer unix.Unlinkat(int(parent.Fd()), temp, 0)
	file := os.NewFile(uintptr(fd), temp)
	_, writeErr := file.Write(content)
	if err := errors.Join(writeErr, file.Sync(), file.Close()); err != nil {
		return err
	}
	return unix.Renameat(int(parent.Fd()), temp, int(parent.Fd()), name)
}

func privateDir(path string) error {
	if err := os.MkdirAll(path, 0700); err != nil {
		return err
	}
	info, err := os.Lstat(path)
	if err != nil {
		return err
	}
	if !info.IsDir() || info.Mode().Perm()&0077 != 0 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Getuid() {
		return errors.New("directory must be owned by the service user and private")
	}
	if real, err := filepath.EvalSymlinks(path); err != nil || real != path {
		return errors.New("private directory may not use a symlink")
	}
	return nil
}

func writeJSON(path string, value any) error {
	content, err := json.Marshal(value)
	if err != nil {
		return err
	}
	parent, err := openDirectory(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer parent.Close()
	return replaceIn(parent, filepath.Base(path), content, 0600)
}

func readJSON(path string, value any) error {
	parent, err := openDirectory(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer parent.Close()
	data, _, err := readIn(parent, filepath.Base(path), maxText)
	if err != nil {
		return err
	}
	return json.Unmarshal(data, value)
}

func copySource(src, dst string) error {
	root, err := openDirectory(src)
	if err != nil {
		return err
	}
	defer root.Close()
	var written int64
	entries := 0
	var walk func(path string, depth int) error
	walk = func(path string, depth int) error {
		if depth > 32 {
			return errors.New("source nesting limit exceeded")
		}
		folder, err := openInside(root, path, unix.O_RDONLY|unix.O_DIRECTORY)
		if err != nil {
			return err
		}
		defer folder.Close()
		for {
			children, err := folder.ReadDir(128)
			if errors.Is(err, io.EOF) {
				return nil
			}
			if err != nil {
				return err
			}
			for _, item := range children {
				entries++
				if entries > maxEntries {
					return errors.New("source entry limit exceeded")
				}
				if restricted(item.Name()) || item.Type()&os.ModeSymlink != 0 {
					continue
				}
				relative := filepath.Join(path, item.Name())
				target := filepath.Join(dst, relative)
				if item.IsDir() {
					if err := os.Mkdir(target, 0700); err != nil {
						return err
					}
					if err := walk(relative, depth+1); err != nil {
						return err
					}
					continue
				}
				if item.Type().IsRegular() {
					file, err := openInside(root, relative, unix.O_RDONLY|unix.O_NONBLOCK)
					if err != nil {
						return fmt.Errorf("cannot safely import %q: %w", relative, err)
					}
					info, err := file.Stat()
					if err != nil {
						file.Close()
						return err
					}
					if !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1 {
						file.Close()
						continue
					}
					data, mode, err := regular(file, min(32<<20, maxWorkspace-written))
					file.Close()
					if err != nil {
						return fmt.Errorf("cannot safely import %q: %w", relative, err)
					}
					written += int64(len(data))
					if err := os.WriteFile(target, data, 0600|mode.Perm()&0100); err != nil {
						return err
					}
				}
			}
		}
	}
	return walk(".", 0)
}

func checkSize(root string) error {
	dir, err := openDirectory(root)
	if err != nil {
		return err
	}
	defer dir.Close()
	return scanWorkspace(dir, false)
}

func scanWorkspace(root *os.File, enforceIsolation bool) error {
	type links struct{ expected, seen uint64 }
	hardlinks := make(map[identity]links)
	var bytes int64
	var entries int
	var scan func(*os.File, int) error
	scan = func(parent *os.File, depth int) error {
		if depth > 128 {
			return errStorage
		}
		for {
			names, err := parent.Readdirnames(128)
			if errors.Is(err, io.EOF) {
				return nil
			}
			if err != nil {
				return err
			}
			for _, name := range names {
				var info unix.Stat_t
				err := unix.Fstatat(int(parent.Fd()), name, &info, unix.AT_SYMLINK_NOFOLLOW)
				if errors.Is(err, unix.ENOENT) {
					continue
				}
				if err != nil {
					return err
				}
				entries++
				bytes += max(info.Size, info.Blocks*512)
				if entries > maxEntries || bytes > maxWorkspace {
					return errStorage
				}
				switch info.Mode & unix.S_IFMT {
				case unix.S_IFDIR:
					child, err := openInside(parent, name, unix.O_RDONLY|unix.O_DIRECTORY)
					if !enforceIsolation && (errors.Is(err, unix.ENOENT) || errors.Is(err, unix.ELOOP) ||
						errors.Is(err, unix.ENOTDIR)) {
						continue
					}
					if err != nil {
						return err
					}
					err = scan(child, depth+1)
					child.Close()
					if err != nil {
						return err
					}
				case unix.S_IFREG:
					if enforceIsolation && info.Nlink > 1 {
						key := identity{Device: info.Dev, Inode: info.Ino}
						entry := hardlinks[key]
						entry.expected = uint64(info.Nlink)
						entry.seen++
						hardlinks[key] = entry
					}
				case unix.S_IFSOCK, unix.S_IFBLK, unix.S_IFCHR:
					if enforceIsolation {
						return errors.New("workspace contains a socket or device requiring local review")
					}
				}
			}
		}
	}
	if err := scan(root, 0); err != nil {
		return err
	}
	for _, entry := range hardlinks {
		if entry.expected != entry.seen {
			return errors.New("workspace contains a hardlink outside the project")
		}
	}
	return nil
}

func validText(data []byte) bool {
	return utf8.Valid(data) && !strings.ContainsRune(string(data), 0)
}
