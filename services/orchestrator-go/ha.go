package orchestrator

import "time"

// HA: heartbeat + failover decision.
type Heartbeat struct {
	Node string
	At   time.Time
}

func FailoverNeeded(last Heartbeat, now time.Time, timeout time.Duration) bool {
	return now.Sub(last.At) > timeout
}

func RestartBackoff(attempt int) time.Duration {
	if attempt > 6 {
		attempt = 6
	}
	return time.Duration(1<<attempt) * time.Second
}
