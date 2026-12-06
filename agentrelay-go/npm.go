package main

import (
	"context"
	"crypto/sha512"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const npmOrigin = "https://registry.npmjs.org"
const npmNamePattern = `[a-z0-9][a-z0-9._-]{0,213}`
const npmVersionPattern = `[0-9][0-9A-Za-z.+-]{0,80}`

var (
	npmName    = regexp.MustCompile(`^(?:@` + npmNamePattern + `/)?` + npmNamePattern + `$`)
	npmVersion = regexp.MustCompile(`^` + npmVersionPattern + `$`)
	npmArchive = regexp.MustCompile(`^/((?:@` + npmNamePattern + `/)?(` + npmNamePattern + `))/-/(` + npmNamePattern + `)-` + npmVersionPattern + `\.tgz$`)
	npmInstall = []string{"/bin/bash", "--noprofile", "--norc", "-ec",
		"cp -r /deps /tmp/npm-cache && exec npm ci --cache=/tmp/npm-cache --offline --ignore-scripts --no-audit --no-fund"}
	metadataSlots  = make(chan struct{}, 2)
	registryClient = directHTTPS(15 * time.Second)
)

func directHTTPS(timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext:         (&net.Dialer{Timeout: 4 * time.Second}).DialContext,
			TLSHandshakeTimeout: 4 * time.Second, ResponseHeaderTimeout: 5 * time.Second,
			IdleConnTimeout: 30 * time.Second, MaxIdleConnsPerHost: 4,
			MaxResponseHeaderBytes: 32 << 10,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

type npmEntry struct {
	Resolved  string `json:"resolved"`
	Integrity string `json:"integrity"`
	Link      bool   `json:"link"`
	InBundle  bool   `json:"inBundle"`
}

func archiveIdentity(name string, entry npmEntry) (string, string, error) {
	path, ok := strings.CutPrefix(entry.Resolved, npmOrigin)
	match := npmArchive.FindStringSubmatch(path)
	if !ok || len(match) != 4 || match[2] != match[3] || match[1] != name || entry.Link || entry.InBundle {
		return "", "", errors.New("only exact tarball URLs on the public npm registry are allowed")
	}
	integrity, ok := strings.CutPrefix(entry.Integrity, "sha512-")
	raw, err := base64.StdEncoding.Strict().DecodeString(integrity)
	if !ok || err != nil || len(raw) != sha512.Size || base64.StdEncoding.EncodeToString(raw) != integrity {
		return "", "", errors.New("each npm archive requires a SHA-512 lock digest")
	}
	return path, hex.EncodeToString(raw), nil
}

func publicTarballs(manifest, lock []byte) (map[string]string, error) {
	var packageJSON map[string]json.RawMessage
	var lockJSON struct {
		Version int                 `json:"lockfileVersion"`
		Entries map[string]npmEntry `json:"packages"`
	}
	if json.Unmarshal(manifest, &packageJSON) != nil || packageJSON == nil || packageJSON["workspaces"] != nil ||
		json.Unmarshal(lock, &lockJSON) != nil || lockJSON.Version != 3 || len(lockJSON.Entries) > 512 {
		return nil, errors.New("expected a single npm package with lockfile v3 and up to 511 dependencies")
	}
	if _, present := lockJSON.Entries[""]; !present {
		return nil, errors.New("npm lockfile root entry is missing")
	}
	result := make(map[string]string)
	for location, entry := range lockJSON.Entries {
		if location == "" {
			continue
		}
		segments := strings.Split(location, "node_modules/")
		if len(segments) < 2 || segments[0] != "" {
			return nil, errors.New("unexpected npm lockfile package path")
		}
		for _, part := range segments[1 : len(segments)-1] {
			if !strings.HasSuffix(part, "/") || !npmName.MatchString(strings.TrimSuffix(part, "/")) {
				return nil, errors.New("unexpected nested npm package path")
			}
		}
		path, digest, err := archiveIdentity(segments[len(segments)-1], entry)
		if err != nil {
			return nil, err
		}
		if prior, present := result[path]; present && prior != digest {
			return nil, errors.New("conflicting checksums in npm lockfile")
		}
		result[path] = digest
	}
	return result, nil
}

func registryGet(ctx context.Context, path, accept string) (io.ReadCloser, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, npmOrigin+path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", accept)
	resp, err := registryClient.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		resp.Body.Close()
		return nil, fmt.Errorf("npm registry returned HTTP %d", resp.StatusCode)
	}
	return resp.Body, nil
}

func npmMetadata(ctx context.Context, name, version string) (map[string]any, error) {
	if !npmName.MatchString(name) || !npmVersion.MatchString(version) {
		return nil, errors.New("use an exact npm package name and version")
	}
	select {
	case metadataSlots <- struct{}{}:
		defer func() { <-metadataSlots }()
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	body, err := registryGet(ctx, "/"+url.PathEscape(name)+"/"+version, "application/json")
	if err != nil {
		return nil, err
	}
	defer body.Close()
	const bound = 512 << 10
	data, err := io.ReadAll(io.LimitReader(body, bound+1))
	if err != nil || len(data) > bound {
		return nil, errors.New("npm metadata unavailable or oversized")
	}
	var record map[string]any
	if json.Unmarshal(data, &record) != nil || record["name"] != name || record["version"] != version {
		return nil, errors.New("unexpected npm metadata identity")
	}
	dist, ok := record["dist"].(map[string]any)
	if !ok {
		return nil, errors.New("invalid npm distribution")
	}
	resolved, _ := dist["tarball"].(string)
	integrity, _ := dist["integrity"].(string)
	entry := npmEntry{Resolved: resolved, Integrity: integrity}
	if _, _, err := archiveIdentity(name, entry); err != nil {
		return nil, err
	}
	result := map[string]any{"resolved": entry.Resolved, "integrity": entry.Integrity}
	for _, key := range []string{"name", "version", "dependencies", "optionalDependencies", "peerDependencies", "engines", "os", "cpu", "bin"} {
		if value, ok := record[key]; ok {
			result[key] = value
		}
	}
	if encoded, err := json.Marshal(result); err != nil || len(encoded) > 24000 {
		return nil, errors.New("npm metadata exceeds response limit")
	}
	return result, nil
}

func npmCache(ctx context.Context, dirname string, project *Project, cwd string) (string, error) {
	root, err := openDirectory(project.work)
	if err != nil {
		return "", err
	}
	defer root.Close()
	manifest, _, err := readIn(root, filepath.Join(cwd, "package.json"), maxText)
	if err != nil {
		return "", err
	}
	lock, _, err := readIn(root, filepath.Join(cwd, "package-lock.json"), 2<<20)
	if err != nil {
		return "", err
	}
	archives, err := publicTarballs(manifest, lock)
	if err != nil {
		return "", err
	}
	cache := filepath.Join(dirname, "npm-cache")
	content := filepath.Join(cache, "_cacache", "content-v2", "sha512")
	if err := os.MkdirAll(content, 0700); err != nil {
		return "", err
	}
	remaining := int64(192 << 20)
	for path, digest := range archives {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		dest := filepath.Join(content, digest[:2], digest[2:4], digest[4:])
		if _, err := os.Stat(dest); err == nil {
			continue
		}
		size, err := downloadArchive(ctx, path, digest, dest, min(remaining, 32<<20))
		if err != nil {
			return "", err
		}
		remaining -= size
	}
	return cache, nil
}

func downloadArchive(ctx context.Context, path, digest, dest string, limit int64) (int64, error) {
	body, err := registryGet(ctx, path, "application/octet-stream")
	if err != nil {
		return 0, err
	}
	defer body.Close()
	if err := os.MkdirAll(filepath.Dir(dest), 0700); err != nil {
		return 0, err
	}
	out, err := os.OpenFile(dest, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return 0, err
	}
	hash := sha512.New()
	n, err := io.Copy(io.MultiWriter(out, hash), io.LimitReader(body, limit+1))
	if err := errors.Join(err, out.Close()); err != nil {
		return 0, err
	}
	if n > limit || hex.EncodeToString(hash.Sum(nil)) != digest {
		return 0, errors.New("npm tarball exceeds byte limit or does not match package-lock.json")
	}
	return n, nil
}
