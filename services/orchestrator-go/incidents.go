package orchestrator

import (
	"sync"
	"time"
)

// Incident mirrors incidents.py lifecycle.
type Incident struct {
	ID        string
	Title     string
	Severity  string
	OpenedAt  time.Time
	ClosedAt  *time.Time
	Responder string
}

type IncidentStore struct {
	mu        sync.Mutex
	incidents map[string]*Incident
}

func NewIncidentStore() *IncidentStore {
	return &IncidentStore{incidents: map[string]*Incident{}}
}

func (s *IncidentStore) Open(incident Incident) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if incident.OpenedAt.IsZero() {
		incident.OpenedAt = time.Now().UTC()
	}
	s.incidents[incident.ID] = &incident
}

func (s *IncidentStore) Close(id string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	incident, ok := s.incidents[id]
	if !ok || incident.ClosedAt != nil {
		return false
	}
	now := time.Now().UTC()
	incident.ClosedAt = &now
	return true
}

func (s *IncidentStore) OpenCount() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	count := 0
	for _, incident := range s.incidents {
		if incident.ClosedAt == nil {
			count++
		}
	}
	return count
}

// Policy mirrors policy_check.py: advisory checks, never self-executing.
type Policy struct {
	Name    string
	Allowed map[string]bool
}

func (p Policy) Check(action string) (bool, string) {
	if p.Allowed[action] {
		return true, ""
	}
	return false, "policy " + p.Name + " does not allow " + action
}

// RBAC mirrors rbac_store.py role checks.
type RBAC struct {
	mu    sync.RWMutex
	roles map[string]string
}

func NewRBAC() *RBAC { return &RBAC{roles: map[string]string{}} }

func (r *RBAC) Assign(user, role string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.roles[user] = role
}

func (r *RBAC) HasRole(user, role string) bool {
	r.mu.RLock()
	defer r.mu.RUnlock()
	return r.roles[user] == role || r.roles[user] == "admin"
}
