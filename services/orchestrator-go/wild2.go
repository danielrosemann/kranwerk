package orchestrator

import (
	"hash/fnv"
	"sort"
	"strings"
	"time"
)

// Batch 2 of deleted wild ideas: real deterministic cores.

// TarotFlags (50): deterministic flag by user+flag hash.
func TarotFlag(user, flag string, percent int) bool {
	h := fnv.New32a()
	h.Write([]byte(user + ":" + flag))
	return int(h.Sum32()%100) < percent
}

// CrystalCapacity (51): linear capacity forecast.
func CrystalCapacity(current []float64, steps int) float64 {
	if len(current) < 2 {
		return 0
	}
	slope := (current[len(current)-1] - current[0]) / float64(len(current)-1)
	return current[len(current)-1] + slope*float64(steps)
}

// FengShuiPlacement (54): spread pods evenly across nodes.
func FengShuiPlacement(pods, nodes int) []int {
	if nodes <= 0 {
		return nil
	}
	out := make([]int, nodes)
	for i := 0; i < pods; i++ {
		out[i%nodes]++
	}
	return out
}

// DejaVuCache (61): seen-before detector with bounded memory.
type DejaVu struct {
	seen map[string]bool
	max  int
}

func NewDejaVu(max int) *DejaVu { return &DejaVu{seen: map[string]bool{}, max: max} }
func (d *DejaVu) Check(key string) bool {
	if d.seen[key] {
		return true
	}
	if len(d.seen) >= d.max {
		d.seen = map[string]bool{}
	}
	d.seen[key] = true
	return false
}

// MandelaDrift (62): config drift between expected and actual.
func MandelaDrift(expected, actual map[string]string) []string {
	var drift []string
	for k, v := range expected {
		if actual[k] != v {
			drift = append(drift, k)
		}
	}
	sort.Strings(drift)
	return drift
}

// ButterflyCanary (63): small canary percent ramps by success.
func ButterflyCanary(successRate float64) int {
	switch {
	case successRate >= 0.99:
		return 50
	case successRate >= 0.95:
		return 10
	case successRate >= 0.90:
		return 1
	default:
		return 0
	}
}

// TetrisPacking (66): first-fit bin packing.
func TetrisPacking(items []int, binSize int) int {
	bins := []int{}
	for _, item := range items {
		placed := false
		for i := range bins {
			if bins[i]+item <= binSize {
				bins[i] += item
				placed = true
				break
			}
		}
		if !placed {
			bins = append(bins, item)
		}
	}
	return len(bins)
}

// ForcePushGuardian (79): block force push to protected branches.
func ForcePushGuardian(branch string, force bool, protected []string) bool {
	if !force {
		return true
	}
	for _, p := range protected {
		if branch == p {
			return false
		}
	}
	return true
}

// JabbaHogKiller (95): pick biggest resource hog over limit.
func JabbaHog(processes map[string]int, limit int) string {
	worst, worstVal := "", limit
	for name, usage := range processes {
		if usage > worstVal {
			worst, worstVal = name, usage
		}
	}
	return worst
}

// R2Health (92): health summary beep code.
func R2Health(checks map[string]bool) string {
	failed := 0
	for _, ok := range checks {
		if !ok {
			failed++
		}
	}
	if failed == 0 {
		return "beep-boop-ok"
	}
	return "beep-" + strings.Repeat("boop-", failed) + "alert"
}

// KesselSLO (99): error budget remaining percent.
func KesselSLO(total, errors int, target float64) float64 {
	if total == 0 {
		return 100
	}
	allowed := float64(total) * (1 - target)
	if allowed == 0 {
		return 0
	}
	remaining := (allowed - float64(errors)) / allowed * 100
	if remaining < 0 {
		return 0
	}
	return remaining
}

// AstrologyRollback (49): rollback advice by failure streak + time.
func AstrologyRollback(failures int, sinceDeploy time.Duration) bool {
	return failures >= 2 && sinceDeploy < time.Hour
}
