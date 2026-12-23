package orchestrator

import (
	"testing"
	"time"
)

func TestSlidingWindow(t *testing.T) {
	r := NewRateLimiter(RateLimitConfig{Requests: 2, WindowSeconds: 60, Strategy: SlidingWindow})
	now := time.Unix(1000, 0)
	if !r.Allow("a", now) || !r.Allow("a", now) || r.Allow("a", now) {
		t.Fatal("expected 2 allowed then blocked")
	}
	if !r.Allow("a", now.Add(61*time.Second)) {
		t.Fatal("expected allowed after window")
	}
}

func TestTokenBucket(t *testing.T) {
	r := NewRateLimiter(RateLimitConfig{Requests: 10, WindowSeconds: 10, Strategy: TokenBucket, BurstSize: 0})
	now := time.Unix(1000, 0)
	for i := 0; i < 10; i++ {
		if !r.Allow("a", now) {
			t.Fatalf("request %d should pass", i)
		}
	}
	if r.Allow("a", now) {
		t.Fatal("bucket empty should block")
	}
	if !r.Allow("a", now.Add(time.Second)) {
		t.Fatal("refill should allow")
	}
}

func TestFlagsAndFreeze(t *testing.T) {
	f := NewFeatureFlags()
	if f.Enabled("nope") {
		t.Fatal("default off")
	}
	f.Set("x", true)
	if !f.Enabled("x") {
		t.Fatal("set on")
	}
	d := &DeployFreeze{}
	d.Freeze(time.Unix(2000, 0), "maintenance")
	if frozen, _ := d.Frozen(time.Unix(1000, 0)); !frozen {
		t.Fatal("should be frozen")
	}
	if frozen, _ := d.Frozen(time.Unix(3000, 0)); frozen {
		t.Fatal("freeze over")
	}
}

func TestEventRecorderAndWebhook(t *testing.T) {
	r := NewEventRecorder(2)
	r.Record(Event{Type: "a"})
	r.Record(Event{Type: "b"})
	r.Record(Event{Type: "c"})
	recent := r.Recent(10)
	if len(recent) != 2 || recent[0].Type != "b" {
		t.Fatalf("ring wrong: %+v", recent)
	}
}

func TestCron(t *testing.T) {
	s, err := ParseCron("30 6 * * 1-5")
	if err != nil {
		t.Fatal(err)
	}
	// 2026-12-23 is a Wednesday; next weekday 06:30 after Wed 07:00 is Thu.
	next := s.Next(time.Date(2026, 12, 23, 7, 0, 0, 0, time.UTC))
	if next.Day() != 24 || next.Hour() != 6 || next.Minute() != 30 {
		t.Fatalf("wrong next: %v", next)
	}
	step, _ := ParseCron("*/15 * * * *")
	if got := step.Next(time.Date(2026, 12, 23, 7, 7, 0, 0, time.UTC)); got.Minute() != 15 {
		t.Fatalf("step wrong: %v", got)
	}
	if _, err := ParseCron("99 * * * *"); err == nil {
		t.Fatal("invalid should fail")
	}
}
