package orchestrator

import (
	"os"
	"strings"
	"sync"
	"time"
)

// FeatureFlags mirrors feature_flags.py: env-driven, default off.
type FeatureFlags struct {
	mu     sync.RWMutex
	values map[string]bool
}

func NewFeatureFlags() *FeatureFlags {
	return &FeatureFlags{values: map[string]bool{}}
}

func (f *FeatureFlags) Set(name string, on bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.values[name] = on
}

func (f *FeatureFlags) Enabled(name string) bool {
	f.mu.RLock()
	if v, ok := f.values[name]; ok {
		f.mu.RUnlock()
		return v
	}
	f.mu.RUnlock()
	env := os.Getenv("FEATURE_" + strings.ToUpper(strings.ReplaceAll(name, "-", "_")))
	return env == "1" || strings.EqualFold(env, "true")
}

// DeployFreeze mirrors deploy_freeze.py: no deploys inside freeze windows.
type DeployFreeze struct {
	mu      sync.RWMutex
	until   time.Time
	reason  string
}

func (d *DeployFreeze) Freeze(until time.Time, reason string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.until, d.reason = until, reason
}

func (d *DeployFreeze) Frozen(now time.Time) (bool, string) {
	d.mu.RLock()
	defer d.mu.RUnlock()
	if now.Before(d.until) {
		return true, d.reason
	}
	return false, ""
}
