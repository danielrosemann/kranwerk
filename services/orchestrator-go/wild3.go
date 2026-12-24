package orchestrator

import (
	"strings"
	"time"
)

// Batch 3: ideas 1-13 real cores.

// DeployToMoon (3): latency budget check, Earth-Moon RTT ~2.6s.
func DeployToMoon(rttMs int) bool { return rttMs >= 2400 && rttMs <= 3000 }

// CoffeeMachineHeal (5): restart advice by error count.
func CoffeeMachineHeal(errors int, lastOk time.Duration) string {
	if errors >= 3 && lastOk > time.Hour {
		return "restart"
	}
	if errors > 0 {
		return "descale"
	}
	return "ok"
}

// GDPRTelepathy (6): strip PII fields before sharing.
func GDPRTelepathy(record map[string]string) map[string]string {
	out := map[string]string{}
	for k, v := range record {
		lk := strings.ToLower(k)
		if strings.Contains(lk, "email") || strings.Contains(lk, "name") || strings.Contains(lk, "ip") {
			continue
		}
		out[k] = v
	}
	return out
}

// GhostK8s (7): find orphaned pods without owner.
func GhostPods(pods map[string]string) []string {
	var ghosts []string
	for pod, owner := range pods {
		if owner == "" {
			ghosts = append(ghosts, pod)
		}
	}
	return ghosts
}

// AdvisoryBoardNo (9): change board rejects risky changes.
func AdvisoryBoardNo(risk int, hasRollback bool) bool {
	return risk > 7 || !hasRollback
}

// DreamCI (11): schedule CI in low-load window.
func DreamCI(hour int) bool { return hour >= 2 && hour <= 5 }

// PostmortemTimeline (12): sort events, find gap.
func PostmortemGap(events []time.Time) time.Duration {
	var max time.Duration
	for i := 1; i < len(events); i++ {
		if gap := events[i].Sub(events[i-1]); gap > max {
			max = gap
		}
	}
	return max
}

// InfiniteStaging (13): staging env name from branch.
func StagingName(branch string) string {
	name := strings.ToLower(branch)
	name = strings.ReplaceAll(name, "/", "-")
	name = strings.ReplaceAll(name, "_", "-")
	if len(name) > 30 {
		name = name[:30]
	}
	return "staging-" + name
}

// YakShaving (15): depth warning.
func YakShaving(depth int) string {
	if depth >= 5 {
		return "stop: too deep"
	}
	if depth >= 3 {
		return "warning"
	}
	return "ok"
}

// SelfApprovingTicket (19): auto-approve low risk with tests.
func SelfApproving(risk int, testsPass bool) bool {
	return risk <= 2 && testsPass
}

// RetroSLA (22): credit percent by downtime.
func RetroSLACredit(downtimeMinutes int) int {
	switch {
	case downtimeMinutes > 1440:
		return 50
	case downtimeMinutes > 240:
		return 25
	case downtimeMinutes > 60:
		return 10
	default:
		return 0
	}
}

// ChaosTherapist (23): chaos experiment safety check.
func ChaosSafe(blastradius int, hasKillSwitch bool) bool {
	return blastradius <= 10 && hasKillSwitch
}
