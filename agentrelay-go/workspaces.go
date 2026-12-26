package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

const maxJobs = 64

var errStorage = errors.New("workspace storage limit exceeded")

type identity struct {
	Device uint64 `json:"device"`
	Inode  uint64 `json:"inode"`
}

type Checkpoint struct {
	Text     string `json:"text"`
	Revision int    `json:"revision"`
}

type Job struct {
	ID          string      `json:"id"`
	RequestID   string      `json:"request_id"`
	SHA         string      `json:"sha256"`
	Status      string      `json:"status"`
	Kind        string      `json:"kind"`
	Client      string      `json:"client"`
	CreatedAt   float64     `json:"created_at"`
	StartedAt   float64     `json:"started_at,omitempty"`
	FinishedAt  float64     `json:"finished_at,omitempty"`
	ExitCode    *int        `json:"exit_code"`
	Diagnostics Diagnostics `json:"diagnostics,omitzero"`
}

type JobPage struct {
	Job
	DurationMS    *int64 `json:"duration_ms"`
	Log           string `json:"log"`
	NextOffset    int64  `json:"next_offset"`
	terminalReady bool
}

type WorkspaceStatus struct {
	Artifacts     string     `json:"artifacts,omitempty"`
	Project       string     `json:"project"`
	Execution     string     `json:"execution"`
	Profile       string     `json:"profile"`
	Registry      bool       `json:"npm_registry_enabled"`
	Browser       *string    `json:"browser_executable"`
	GoNavigation  bool       `json:"go_navigation_available"`
	GoBuild       bool       `json:"go_build_toolchain_available"`
	BuildRuntimes []string   `json:"build_runtimes"`
	Jobs          []Job      `json:"recent_jobs"`
	Context       Checkpoint `json:"context"`
	LocalReview   bool       `json:"requires_local_review"`
}

type Settings struct {
	Cwd        string
	Argv       []string
	Limits     time.Duration
	Kind       string
	Rows       uint16
	Columns    uint16
	Inspection bool
	Internal   bool
}

type operation struct {
	job           Job
	cancel        context.CancelFunc
	tty           *os.File
	inputReceipts map[string]terminalInputReceipt
	pendingInput  string
}

type Project struct {
	name, work, state string
	readOnly          bool
	identity          identity
	mu                sync.Mutex
	active            *operation
	quarantined       bool
}

type Manager struct {
	hostMu    sync.Mutex
	config    Config
	mu        sync.RWMutex
	projects  map[string]*Project
	lifetime  context.Context
	stop      context.CancelFunc
	jobs      sync.WaitGroup
	workers   chan struct{}
	admission chan struct{}
	instance  *os.File
	auditMu   sync.Mutex
}

func timestamp() float64 { return float64(time.Now().UnixNano()) / 1e9 }

func openManager(config Config) (*Manager, error) {
	for _, directory := range []string{config.Workspace, config.State} {
		if config.Personal && directory == config.Workspace {
			if err := personalRoot(directory); err != nil {
				return nil, err
			}
			continue
		}
		if err := privateDir(directory); err != nil {
			return nil, err
		}
	}
	instance, err := os.OpenFile(filepath.Join(config.State, "service.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err := unix.Flock(int(instance.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		instance.Close()
		return nil, errors.New("another AgentRelay server owns this state")
	}
	lifetime, stop := context.WithCancel(context.Background())
	manager := &Manager{
		config: config, projects: make(map[string]*Project), lifetime: lifetime, stop: stop, instance: instance,
		workers: make(chan struct{}, config.Workers), admission: make(chan struct{}, config.Workers*2),
	}
	if err := manager.recover(); err != nil {
		manager.Close()
		return nil, err
	}
	if err := manager.recoverHostOperations(); err != nil {
		manager.Close()
		return nil, err
	}
	return manager, nil
}

func (m *Manager) Close() {
	m.mu.Lock()
	m.stop()
	m.mu.Unlock()
	m.jobs.Wait()
	m.instance.Close()
}

func (m *Manager) recover() error {
	folders, err := os.ReadDir(m.config.State)
	if err != nil {
		return err
	}
	for _, folder := range folders {
		if !folder.IsDir() || !projectPattern.MatchString(folder.Name()) {
			continue
		}
		p := m.projectPaths(folder.Name())
		if err := readJSON(filepath.Join(p.state, "project.json"), &p.identity); err != nil {
			if errors.Is(err, os.ErrNotExist) {
				continue
			}
			return err
		}
		// Every later operation verifies the folder again, so an unavailable
		// workspace stays refused without stopping the other projects.
		if err := p.verify(); err != nil {
			log.Printf("AgentRelay project %q: %v", p.name, err)
		}
		records, err := p.records(true)
		if err != nil {
			return err
		}
		for _, job := range records {
			if job.Status == "storage_limit" && checkSize(p.work) != nil {
				p.quarantined = true
			}
			if job.Status != "queued" && job.Status != "running" && job.Status != "cleanup_pending" {
				continue
			}
			if job.Status != "queued" && !scopeGone(job.ID) {
				stopScope(job.ID)
				if !scopeGone(job.ID) {
					return errors.New("previous AgentRelay process scope is still active")
				}
			}
			job.Status, job.ExitCode, job.FinishedAt = "interrupted", nil, timestamp()
			if err := p.save(job); err != nil {
				return err
			}
			m.audit(p.name, job.Client, "interrupted", map[string]any{"job": job.ID})
		}
		m.projects[p.name] = p
	}
	return nil
}

func (m *Manager) projectPaths(name string) *Project {
	leaf := name
	if alias, ok := m.config.PersonalProjects[name]; ok && m.config.Personal {
		leaf = alias
	}
	return &Project{name: name, work: filepath.Join(m.config.Workspace, leaf),
		state: filepath.Join(m.config.State, name), readOnly: slices.Contains(m.config.ReadOnly, name)}
}

func (m *Manager) project(name string) (*Project, error) {
	m.mu.RLock()
	p := m.projects[name]
	m.mu.RUnlock()
	if p == nil {
		return nil, errors.New("unknown workspace")
	}
	return p, nil
}

func (m *Manager) names() (projects, sources []string) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	projects, sources = []string{}, []string{}
	for name := range m.projects {
		projects = append(projects, name)
	}
	for name := range m.config.Sources {
		sources = append(sources, name)
	}
	sort.Strings(projects)
	sort.Strings(sources)
	return projects, sources
}

func (m *Manager) create(name, source, client string) (*Project, error) {
	path, allowed := m.config.Sources[source]
	if !projectPattern.MatchString(name) || (source != "" && !allowed) {
		return nil, errors.New("invalid name or source not locally approved")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.lifetime.Err() != nil || len(m.projects) >= 128 || m.projects[name] != nil {
		return nil, errors.New("workspace already exists or workspace limit reached")
	}
	if _, registered := m.config.PersonalProjects[name]; registered {
		return nil, errors.New("reserved personal project")
	}
	p := m.projectPaths(name)
	if err := os.Mkdir(p.work, 0700); err != nil {
		return nil, err
	}
	installed := false
	ownState := false
	defer func() {
		if !installed {
			if m.config.Personal {
				// A user may already have started editing a new host folder.
				_ = os.Remove(p.work)
			} else {
				_ = os.RemoveAll(p.work)
			}
			if ownState {
				_ = os.RemoveAll(p.state)
			}
		}
	}()
	if err := os.Mkdir(p.state, 0700); err != nil {
		return nil, err
	}
	ownState = true
	if source != "" {
		if err := copySource(path, p.work); err != nil {
			return nil, err
		}
	}
	id, err := directoryIdentity(p.work)
	if err != nil {
		return nil, err
	}
	p.identity = id
	if err := writeJSON(filepath.Join(p.state, "project.json"), id); err != nil {
		return nil, err
	}
	installed = true
	m.projects[name] = p
	m.audit(name, client, "workspace_created", map[string]any{"source": source})
	return p, nil
}

func directoryIdentity(path string) (identity, error) {
	f, err := openDirectory(path)
	if err != nil {
		return identity{}, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return identity{}, err
	}
	sys := info.Sys().(*syscall.Stat_t)
	return identity{Device: sys.Dev, Inode: sys.Ino}, nil
}

var errWorkspaceUnavailable = errors.New("workspace replaced or unavailable. Local review required")

func (p *Project) verify() error {
	id, err := directoryIdentity(p.work)
	if err != nil || id != p.identity {
		return errWorkspaceUnavailable
	}
	return nil
}

// records lists the project's jobs, newest first. At startup (strict) any
// unreadable job file stops the load, because it may describe a process that
// is still running. Afterwards a damaged record is renamed to .job.corrupt and
// skipped, so one bad file cannot fail every later run in the project.
func (p *Project) records(strict bool) ([]Job, error) {
	files, err := os.ReadDir(p.state)
	if err != nil {
		return nil, err
	}
	list := []Job{}
	for _, file := range files {
		id, match := strings.CutSuffix(file.Name(), ".job")
		if !match || !idPattern.MatchString(id) || !file.Type().IsRegular() {
			continue
		}
		var job Job
		err := readJSON(filepath.Join(p.state, file.Name()), &job)
		damaged := damagedJSON(err)
		if err == nil && job.ID != id {
			err, damaged = errors.New("invalid persisted job identity"), true
		}
		if err != nil {
			if strict || !damaged {
				return nil, err
			}
			_ = os.Rename(filepath.Join(p.state, file.Name()), filepath.Join(p.state, file.Name()+".corrupt"))
			continue
		}
		list = append(list, job)
	}
	sort.Slice(list, func(i, j int) bool { return list[i].CreatedAt > list[j].CreatedAt })
	return list, nil
}

// damagedJSON reports a file whose bytes are not a valid job record, as
// opposed to an I/O or safety error that may be transient.
func damagedJSON(err error) bool {
	var syntax *json.SyntaxError
	var kind *json.UnmarshalTypeError
	return errors.As(err, &syntax) || errors.As(err, &kind) || errors.Is(err, io.ErrUnexpectedEOF)
}

func (p *Project) save(job Job) error { return writeJSON(filepath.Join(p.state, job.ID+".job"), job) }

func (m *Manager) status(p *Project) (WorkspaceStatus, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	value := WorkspaceStatus{Project: p.name, Execution: "Direct chat_run / chat_pipeline in this offline workspace. Inspect chat_job, repair and retest. No Baton approval.",
		Profile: "development", Registry: m.config.Registry && !p.readOnly, LocalReview: p.quarantined,
		GoNavigation: m.config.Gopls != "", GoBuild: m.config.GoBuildToolchain != "", BuildRuntimes: m.config.BuildRuntimes.available()}
	if p.readOnly {
		value.Profile = "read_only"
	} else if _, ok := m.config.artifactPolicy(p.name); ok {
		value.Artifacts = "Read /artifacts in chat_run. Export a new /work file with chat_run argv [agentrelay-export, basename, lowercase_sha256]."
	}
	if m.config.Personal {
		value.Execution = "Private WSL user session with normal filesystem and network access. Run chat_run, chat_pipeline and chat_terminal_open directly. Use pwd and real host paths. No Baton."
		value.Profile = "personal"
		value.BuildRuntimes = []string{}
		value.Artifacts = ""
	}
	if m.config.Browser != "" {
		browser := "/browser/" + filepath.Base(m.config.Browser)
		value.Browser = &browser
	}
	if err := p.verify(); err != nil {
		return value, err
	}
	if err := readJSON(filepath.Join(p.state, "note.json"), &value.Context); err != nil && !errors.Is(err, os.ErrNotExist) {
		return value, err
	}
	records, err := p.records(false)
	if err != nil {
		return value, err
	}
	value.Jobs = records[:min(len(records), 10)]
	for i := range value.Jobs {
		value.Jobs[i].Diagnostics = Diagnostics{}
	}
	return value, nil
}

func (m *Manager) checkpoint(p *Project, text string, expected int, client string) (Checkpoint, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	var value Checkpoint
	if len(text) > 4096 || !validText([]byte(text)) {
		return value, errors.New("checkpoint exceeds 4096 UTF-8 bytes")
	}
	path := filepath.Join(p.state, "note.json")
	if err := readJSON(path, &value); err != nil && !errors.Is(err, os.ErrNotExist) {
		return value, err
	}
	if expected != value.Revision {
		return value, errors.New("checkpoint changed. Refresh workspace status")
	}
	value = Checkpoint{Text: text, Revision: expected + 1}
	if err := writeJSON(path, value); err != nil {
		return value, err
	}
	m.audit(p.name, client, "context_updated", map[string]any{"revision": value.Revision})
	return value, nil
}

type FileResult struct {
	Path string  `json:"path"`
	Text *string `json:"text,omitempty"`
	SHA  string  `json:"sha256"`
}

func (m *Manager) file(p *Project, relative, expected string, text *string, client string) (FileResult, error) {
	var result FileResult
	path, err := projectPath(relative)
	if err != nil || path == "." {
		return result, errors.New("expected a relative project file")
	}
	for _, part := range strings.Split(relative, "/") {
		if restricted(part) {
			return result, errors.New("restricted project path")
		}
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.active != nil || p.quarantined {
		return result, errors.New("workspace is busy or requires local review")
	}
	if text != nil && p.readOnly {
		return result, errors.New("read-only project")
	}
	if err := p.verify(); err != nil {
		return result, err
	}
	root, err := openDirectory(p.work)
	if err != nil {
		return result, err
	}
	defer root.Close()
	data, mode, err := readIn(root, path, maxText)
	current := "NEW"
	if err == nil {
		current = digest(data)
	} else if !errors.Is(err, os.ErrNotExist) || text == nil {
		return result, err
	}
	if text == nil {
		if !validText(data) {
			return result, errors.New("expected UTF-8 text")
		}
		value := string(data)
		return FileResult{Path: path, Text: &value, SHA: current}, nil
	}
	data = []byte(*text)
	if len(data) > maxText || !validText(data) || current != expected {
		return result, errors.New("invalid text or stale file digest")
	}
	parent, err := openInside(root, filepath.Dir(path), unix.O_RDONLY|unix.O_DIRECTORY)
	if err != nil {
		return result, err
	}
	defer parent.Close()
	if err := replaceIn(parent, filepath.Base(path), data, 0600|uint32(mode.Perm()&0100)); err != nil {
		return result, err
	}
	sha := digest(data)
	m.audit(p.name, client, "file_written", map[string]any{"path": path, "sha256": sha})
	return FileResult{Path: path, SHA: sha}, nil
}

func (m *Manager) start(p *Project, request, client string, settings Settings) (Job, error) {
	var job Job
	cwd, err := projectPath(settings.Cwd)
	if err != nil {
		return job, err
	}
	settings.Cwd = cwd
	if !requestPattern.MatchString(request) || settings.Limits < time.Second || settings.Limits > 900*time.Second {
		return job, errors.New("invalid request ID or timeout")
	}
	if err := checkArgs(settings.Argv); err != nil {
		return job, err
	}
	args, err := json.Marshal(settings)
	if err != nil {
		return job, err
	}
	signature := digest(args)
	m.mu.RLock()
	defer m.mu.RUnlock()
	if m.lifetime.Err() != nil {
		return job, errors.New("AgentRelay is closing")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.readOnly && !settings.Inspection {
		return job, errors.New("read-only project")
	}
	if settings.Kind == "npm_install" && !m.config.Registry {
		return job, errors.New("npm registry is disabled by local policy")
	}
	if err := p.verify(); err != nil {
		return job, err
	}
	previous, err := p.records(false)
	if err != nil {
		return job, err
	}
	for _, old := range previous {
		if old.RequestID == request {
			if old.SHA != signature {
				return job, errors.New("request ID already used for different inputs")
			}
			return old, nil
		}
	}
	if p.active != nil || p.quarantined {
		return job, errors.New("workspace is busy or requires local review")
	}
	select {
	case m.admission <- struct{}{}:
	default:
		return job, errors.New("AgentRelay queue is full")
	}
	accepted := false
	defer func() {
		if !accepted {
			<-m.admission
		}
	}()
	root, err := openDirectory(p.work)
	if err != nil {
		return job, err
	}
	defer root.Close()
	dir, err := openInside(root, cwd, unix.O_RDONLY|unix.O_DIRECTORY)
	if err != nil {
		return job, errors.New("working directory is unavailable or symlinked")
	}
	dir.Close()
	guard, err := os.OpenFile(filepath.Join(m.config.State, "upgrade.lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return job, err
	}
	defer func() {
		if !accepted {
			guard.Close()
		}
	}()
	if unix.Flock(int(guard.Fd()), unix.LOCK_SH|unix.LOCK_NB) != nil {
		return job, errors.New("AgentRelay is draining for an upgrade")
	}
	for _, old := range previous[min(len(previous), maxJobs-1):] {
		_ = os.Remove(filepath.Join(p.state, old.ID+".job"))
		_ = os.Remove(filepath.Join(p.state, old.ID+".log"))
	}
	job = Job{ID: newID(), RequestID: request, SHA: signature, Status: "queued", Kind: settings.Kind,
		Client: client, CreatedAt: timestamp()}
	if err := p.save(job); err != nil {
		return Job{}, err
	}
	ctx, cancel := context.WithCancel(m.lifetime)
	op := &operation{job: job, cancel: cancel}
	p.active = op
	m.jobs.Add(1)
	accepted = true
	m.audit(p.name, client, "queued", map[string]any{"job": job.ID, "sha256": signature, "kind": job.Kind})
	go m.run(ctx, p, op, settings, guard)
	return job, nil
}

func (p *Project) processes() ([]managedProcess, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.active == nil {
		return []managedProcess{}, nil
	}
	var job Job
	if err := readJSON(filepath.Join(p.state, p.active.job.ID+".job"), &job); err != nil {
		return nil, err
	}
	if !active(job.Status) {
		return []managedProcess{}, nil
	}
	return []managedProcess{{Job: job, TerminalReady: p.active.tty != nil}}, nil
}

func (p *Project) page(id string, offset int64, limit int) (JobPage, error) {
	value, chunk, err := p.readJobPage(id, offset, limit)
	// Leave incomplete UTF-8 at a page boundary for the next read. A
	// short final chunk is complete even if the process emitted invalid bytes.
	if limit >= utf8.UTFMax && len(chunk) > 0 && (len(chunk) == limit || active(value.Status)) {
		end := len(chunk) - 1
		for end > 0 && len(chunk)-end < utf8.UTFMax && !utf8.RuneStart(chunk[end]) {
			end--
		}
		if !utf8.FullRune(chunk[end:]) {
			chunk = chunk[:end]
			value.NextOffset = offset + int64(end)
		}
	}
	value.Log = strings.ToValidUTF8(string(chunk), "\uFFFD")
	return value, err
}

func (p *Project) readJobPage(id string, offset int64, limit int) (JobPage, []byte, error) {
	value := JobPage{NextOffset: offset}
	if !idPattern.MatchString(id) || offset < 0 || offset > maxLog || limit < 0 || limit > 32768 {
		return value, nil, errors.New("invalid operation ID or log window")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if err := readJSON(filepath.Join(p.state, id+".job"), &value.Job); err != nil {
		return value, nil, err
	}
	value.terminalReady = p.active != nil && p.active.job.ID == id && p.active.tty != nil
	if value.StartedAt != 0 && value.FinishedAt != 0 {
		elapsed := max(int64((value.FinishedAt-value.StartedAt)*1000), 0)
		value.DurationMS = &elapsed
	}
	if limit == 0 {
		return value, nil, nil
	}
	f, err := os.Open(filepath.Join(p.state, id+".log"))
	if errors.Is(err, os.ErrNotExist) {
		return value, nil, nil
	}
	if err != nil {
		return value, nil, err
	}
	defer f.Close()
	buf := make([]byte, limit)
	n, err := f.ReadAt(buf, offset)
	value.NextOffset = offset + int64(n)
	if errors.Is(err, io.EOF) {
		err = nil
	}
	return value, buf[:n], err
}

func (m *Manager) audit(project, client, action string, data map[string]any) {
	m.auditMu.Lock()
	defer m.auditMu.Unlock()
	path := filepath.Join(m.config.State, "audit.jsonl")
	if info, err := os.Stat(path); err == nil && info.Size() >= 1<<20 {
		for i := 3; i >= 1; i-- {
			_ = os.Rename(fmt.Sprintf("%s.%d", path, i), fmt.Sprintf("%s.%d", path, i+1))
		}
		_ = os.Rename(path, path+".1")
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if err != nil {
		log.Print("AgentRelay audit sink unavailable")
		return
	}
	defer file.Close()
	data["project"], data["client"], data["action"], data["at"] = project, client, action, timestamp()
	if err := json.NewEncoder(file).Encode(data); err != nil {
		log.Print("AgentRelay audit write failed")
	}
}
