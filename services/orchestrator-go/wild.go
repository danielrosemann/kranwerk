package orchestrator

import (
	"hash/fnv"
	"math"
	"time"
)

// Wild ideas from deleted traumalang-wild-go, real cores, no stubs.
// Each is advisory/deterministic, flag-gated by caller.

// MoonPhaseGate (idea 20): deploy gate by lunar phase.
func MoonPhase(t time.Time) float64 {
	const synodic = 29.530588853
	known := time.Date(2000, 1, 6, 18, 14, 0, 0, time.UTC)
	days := t.Sub(known).Hours() / 24
	phase := math.Mod(days, synodic) / synodic
	if phase < 0 {
		phase += 1
	}
	return phase
}
func MoonGateAllows(t time.Time) bool {
	p := MoonPhase(t)
	return p > 0.03 && p < 0.97 // avoid new moon deploys
}

// HoroscopeRouting (idea 17): deterministic on-call pick by date+service.
func HoroscopeRoute(service string, responders []string, t time.Time) string {
	if len(responders) == 0 {
		return ""
	}
	h := fnv.New32a()
	h.Write([]byte(service + t.Format("2006-01-02")))
	return responders[int(h.Sum32())%len(responders)]
}

// KarmaFreeze (idea 48): freeze deploys after repeated failures.
func KarmaFreeze(recentFailures int) bool { return recentFailures >= 3 }

// CoffeeQueue (idea 21): fair queue position by wait + urgency.
func CoffeeQueueScore(waitMinutes, urgency int) int {
	return waitMinutes + urgency*5
}

// BlameGitOps (idea 16): last author per file is the reviewer.
func BlameReviewer(authors []string) string {
	if len(authors) == 0 {
		return ""
	}
	return authors[len(authors)-1]
}

// MeetingCron (idea 14): meeting that could have been a cronjob detector.
func CouldBeCron(participants int, hasAgenda bool, recurring bool) bool {
	return recurring && !hasAgenda && participants <= 3
}

// SolarAutoscaler (idea 10): scale hint by solar elevation proxy (hour).
func SolarScaleHint(hour int) int {
	if hour >= 9 && hour <= 17 {
		return 2
	}
	return 1
}
