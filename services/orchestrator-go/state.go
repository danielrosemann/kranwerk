package orchestrator

import (
	"fmt"
	"sync"
	"time"
)

// DeploymentState mirrors deployment_state.py lifecycle.
type DeploymentState string

const (
	StatePending   DeploymentState = "pending"
	StateDeploying DeploymentState = "deploying"
	StateHealthy   DeploymentState = "healthy"
	StateDegraded  DeploymentState = "degraded"
	StateFailed    DeploymentState = "failed"
	StateRolledBack DeploymentState = "rolled_back"
)

var allowedTransitions = map[DeploymentState][]DeploymentState{
	StatePending:   {StateDeploying, StateFailed},
	StateDeploying: {StateHealthy, StateDegraded, StateFailed},
	StateHealthy:   {StateDegraded, StateDeploying},
	StateDegraded:  {StateHealthy, StateFailed, StateRolledBack},
	StateFailed:    {StateRolledBack, StateDeploying},
	StateRolledBack: {StateDeploying},
}

type Deployment struct {
	mu      sync.Mutex
	State   DeploymentState
	History []DeploymentState
	Updated time.Time
}

func NewDeployment() *Deployment {
	return &Deployment{State: StatePending, Updated: time.Now().UTC()}
}

func (d *Deployment) Transition(to DeploymentState) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	for _, allowed := range allowedTransitions[d.State] {
		if allowed == to {
			d.History = append(d.History, d.State)
			d.State = to
			d.Updated = time.Now().UTC()
			return nil
		}
	}
	return fmt.Errorf("transition %s -> %s not allowed", d.State, to)
}

// SLOBudget mirrors slo_budget.py: error budget from success ratio.
type SLOBudget struct {
	Target   float64 // e.g. 0.999
	Total    int64
	Failures int64
}

func (s *SLOBudget) Record(success bool) {
	s.Total++
	if !success {
		s.Failures++
	}
}

func (s *SLOBudget) Remaining() float64 {
	if s.Total == 0 {
		return 1
	}
	allowed := (1 - s.Target) * float64(s.Total)
	if allowed == 0 {
		return 0
	}
	remaining := 1 - float64(s.Failures)/allowed
	if remaining < 0 {
		return 0
	}
	return remaining
}

func (s *SLOBudget) Exhausted() bool { return s.Remaining() <= 0 }
