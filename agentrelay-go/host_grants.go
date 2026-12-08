package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
)

// Automatic permission is intentionally narrower than the manually reviewed catalog.
// Host builds/tests may execute arbitrary project code; they never qualify here.
func (op HostOperation) alwaysEligible() bool {
	if op.Release != nil || !op.AllowAlways || len(op.Argv) < 4 || len(op.Argv) > 5 || op.Argv[0] != "/usr/bin/systemctl" || op.Argv[1] != "--user" || op.Argv[2] != "is-active" {
		return false
	}
	seen := map[string]bool{}
	for _, unit := range op.Argv[3:] {
		if (unit != "agentrelay.service" && unit != "agentrelay-openai-tunnel.service") || seen[unit] {
			return false
		}
		seen[unit] = true
	}
	return true
}

type HostGrant struct {
	ID         string  `json:"id"`
	Operation  string  `json:"operation"`
	Client     string  `json:"client"`
	Definition string  `json:"definition"`
	Operator   string  `json:"operator"`
	Created    float64 `json:"created_at"`
}

type hostGrantView struct {
	HostGrant
	Active  bool     `json:"active"`
	Command []string `json:"argv,omitempty"`
}

func hostGrantDefinition(op HostOperation, name, client string) string {
	data, _ := json.Marshal([]any{op, name, client})
	return digest(data)
}
func (m *Manager) hostOperator(operator string) bool {
	return m.config.TailnetDashboard != nil && operator == "tailnet:"+m.config.TailnetDashboard.UserLogin
}
func (m *Manager) hostGrantPath() string { return filepath.Join(m.hostDir(), "grants.json") }

// Callers hold hostMu. A damaged permission file must never authorize execution.
func (m *Manager) hostGrants() ([]HostGrant, error) {
	grants := []HostGrant{}
	if err := readJSON(m.hostGrantPath(), &grants); errors.Is(err, os.ErrNotExist) {
		return grants, nil
	} else if err != nil {
		return nil, errors.New("host permissions unavailable")
	}
	if len(grants) > 128 {
		return nil, errors.New("host permissions invalid")
	}
	seen := map[string]bool{}
	for _, g := range grants {
		if !idPattern.MatchString(g.ID) || seen[g.ID] || !projectPattern.MatchString(g.Operation) || g.Client == "" || len(g.Client) > 256 || len(g.Definition) != 64 || g.Created <= 0 || g.Operator == "" {
			return nil, errors.New("host permissions invalid")
		}
		seen[g.ID] = true
	}
	if grants == nil {
		grants = []HostGrant{}
	}
	return grants, nil
}
func (m *Manager) hostGrantActive(g HostGrant) bool {
	if m.config.HostOperations == nil || !m.hostOperator(g.Operator) {
		return false
	}
	op, ok := m.config.HostOperations.Operations[g.Operation]
	return ok && op.alwaysEligible() && g.Definition == hostGrantDefinition(op, g.Operation, g.Client)
}
func (m *Manager) matchHostGrant(a HostAction, grants []HostGrant) (HostGrant, bool) {
	if !a.alwaysEligible() {
		return HostGrant{}, false
	}
	for _, g := range grants {
		if g.Operation == a.Operation && g.Client == a.Client && m.hostGrantActive(g) && g.Definition == hostGrantDefinition(a.HostOperation, a.Operation, a.Client) {
			return g, true
		}
	}
	return HostGrant{}, false
}
func (m *Manager) saveHostGrant(a HostAction, operator string) error {
	if !m.hostOperator(operator) || !a.alwaysEligible() {
		return errors.New("always allow is unavailable")
	}
	grants, err := m.hostGrants()
	if err != nil {
		return err
	}
	if _, ok := m.matchHostGrant(a, grants); ok {
		return nil
	}
	if len(grants) >= 128 {
		return errors.New("host permission limit reached; revoke unused permissions")
	}
	g := HostGrant{ID: newID(), Operation: a.Operation, Client: a.Client, Definition: hostGrantDefinition(a.HostOperation, a.Operation, a.Client), Operator: operator, Created: timestamp()}
	grants = append(grants, g)
	if err := writeJSON(m.hostGrantPath(), grants); err != nil {
		return err
	}
	m.audit("", operator, "host_permission_granted", map[string]any{"grant": g.ID, "operation": g.Operation, "client_id": g.Client, "definition": g.Definition})
	return nil
}
func (m *Manager) hostGrantViews(grants []HostGrant) []hostGrantView {
	views := make([]hostGrantView, 0, len(grants))
	for _, g := range grants {
		v := hostGrantView{HostGrant: g, Active: m.hostGrantActive(g)}
		if v.Active {
			v.Command = m.config.HostOperations.Operations[g.Operation].Argv
		}
		views = append(views, v)
	}
	return views
}
func (m *Manager) revokeHostGrant(id, operator string) error {
	if !idPattern.MatchString(id) || !m.hostOperator(operator) {
		return errors.New("permission unavailable")
	}
	m.hostMu.Lock()
	defer m.hostMu.Unlock()
	grants, err := m.hostGrants()
	if err != nil {
		return err
	}
	for i, g := range grants {
		if g.ID != id {
			continue
		}
		if err := writeJSON(m.hostGrantPath(), append(grants[:i:i], grants[i+1:]...)); err != nil {
			return err
		}
		m.audit("", operator, "host_permission_revoked", map[string]any{"grant": id, "operation": g.Operation, "client_id": g.Client})
		return nil
	}
	// Retried revocations are safe and never grant authority.
	return nil
}
