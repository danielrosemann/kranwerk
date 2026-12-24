package orchestrator

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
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

func TestWebhookSignature(t *testing.T) {
	body := []byte(`{"action":"push"}`)
	mac := hmac.New(sha256.New, []byte("s3cret"))
	mac.Write(body)
	sig := "sha256=" + hex.EncodeToString(mac.Sum(nil))
	if !VerifyGitHubSignature("s3cret", body, sig) {
		t.Fatal("valid signature rejected")
	}
	if VerifyGitHubSignature("", body, sig) || VerifyGitHubSignature("s3cret", body, "sha256=bad") {
		t.Fatal("invalid accepted")
	}
	g := NewReplayGuard(10)
	if !g.Check(sig) || g.Check(sig) {
		t.Fatal("replay guard wrong")
	}
}

func TestDeploymentAndSLO(t *testing.T) {
	d := NewDeployment()
	if err := d.Transition(StateHealthy); err == nil {
		t.Fatal("pending->healthy must fail")
	}
	if err := d.Transition(StateDeploying); err != nil {
		t.Fatal(err)
	}
	if err := d.Transition(StateHealthy); err != nil {
		t.Fatal(err)
	}
	s := &SLOBudget{Target: 0.99}
	for i := 0; i < 100; i++ {
		s.Record(i != 0)
	}
	if s.Exhausted() {
		t.Fatal("1 failure in 100 at 99% target is exactly budget, not exhausted beyond")
	}
	s.Record(false)
	if !s.Exhausted() {
		t.Fatal("budget should be exhausted")
	}
}

func TestIncidentsPolicyRBAC(t *testing.T) {
	s := NewIncidentStore()
	s.Open(Incident{ID: "1", Title: "down", Severity: "high"})
	if s.OpenCount() != 1 || !s.Close("1") || s.OpenCount() != 0 {
		t.Fatal("incident lifecycle wrong")
	}
	p := Policy{Name: "deploy", Allowed: map[string]bool{"read": true}}
	if ok, _ := p.Check("delete"); ok {
		t.Fatal("policy should deny")
	}
	r := NewRBAC()
	r.Assign("daniel", "admin")
	if !r.HasRole("daniel", "anything") {
		t.Fatal("admin should pass")
	}
}

func TestWildIdeas(t *testing.T) {
	if MoonPhase(time.Now()) < 0 || MoonPhase(time.Now()) > 1 {
		t.Fatal("moon phase range")
	}
	if HoroscopeRoute("api", []string{"a", "b"}, time.Now()) == "" {
		t.Fatal("route empty")
	}
	if !KarmaFreeze(3) || KarmaFreeze(1) {
		t.Fatal("karma")
	}
	if !CouldBeCron(2, false, true) {
		t.Fatal("cron meeting")
	}
}

func TestWildBatch2(t *testing.T) {
	if TetrisPacking([]int{6, 6, 4, 4}, 10) != 2 {
		t.Fatal("tetris")
	}
	if ForcePushGuardian("main", true, []string{"main"}) {
		t.Fatal("force push guard")
	}
	if ButterflyCanary(0.995) != 50 || ButterflyCanary(0.5) != 0 {
		t.Fatal("canary")
	}
	d := NewDejaVu(10)
	if d.Check("x") || !d.Check("x") {
		t.Fatal("dejavu")
	}
	if len(MandelaDrift(map[string]string{"a": "1"}, map[string]string{"a": "2"})) != 1 {
		t.Fatal("drift")
	}
}

func TestWildBatch3(t *testing.T) {
	if StagingName("Feature/My_Branch") != "staging-feature-my-branch" {
		t.Fatal("staging name")
	}
	if RetroSLACredit(300) != 25 {
		t.Fatal("sla credit")
	}
	if len(GDPRTelepathy(map[string]string{"email": "a@b.c", "cpu": "3"})) != 1 {
		t.Fatal("gdpr strip")
	}
}

func TestWildBatch4(t *testing.T) {
	if ComplianceCheck(true, true, false) != 70 { t.Fatal("compliance") }
	if SaturnLoadBalancer([]int{5, 2, 9}) != 1 { t.Fatal("lb") }
	if len(ZombieProcesses(map[int]string{1: "Z", 2: "R"})) != 1 { t.Fatal("zombie") }
}

func TestWildBatch5(t *testing.T) {
	if AuraRBAC(95) != "admin" { t.Fatal("aura") }
	if len(DominoCascade(map[string][]string{"a": {"b"}, "b": {"c"}}, "a")) != 2 { t.Fatal("domino") }
	if TransporterDeploy(true, false) != "stay" { t.Fatal("transporter") }
}

func TestWildBatch6(t *testing.T) {
	if DroidPool(10, 3) != 4 { t.Fatal("droid") }
	if ColdStorage(400) != "glacier" { t.Fatal("cold") }
	if len(LightsaberTail([]string{"a","b","c"}, 2)) != 2 { t.Fatal("tail") }
}

func TestWildBatch7(t *testing.T) {
	if QuantumSolar(6000) != "full-power" { t.Fatal("solar") }
	if JupiterVolume(2000) != "jupiter" { t.Fatal("volume") }
	if !UfoWebhook("UFO spotted") { t.Fatal("ufo") }
}

func TestWildFinal(t *testing.T) {
	if ChakraServices(map[string]bool{"a": true, "b": false}) != 50 { t.Fatal("chakra") }
	if Finale(100) != "quantum-finale" { t.Fatal("finale") }
	if !GhostExec("ls") || GhostExec("rm -rf /") { t.Fatal("ghost") }
}

func TestHardening(t *testing.T) {
	if DockerProxyAllowed("GET", "/containers/abc/exec") { t.Fatal("exec denied") }
	if !DockerProxyAllowed("GET", "/containers/json") { t.Fatal("list allowed") }
	if DockerProxyAllowed("DELETE", "/containers/abc") { t.Fatal("delete denied") }
	if TenantGuard("") { t.Fatal("tenant required") }
	if DBDriver("postgres://x") != "postgres" { t.Fatal("db driver") }
	if Leader([]string{"a", "b"}, map[string]bool{"b": true}) != "b" { t.Fatal("leader") }
}

func TestTenancy(t *testing.T) {
	if _, err := TenantKey("", "x"); err == nil { t.Fatal("tenant key guard") }
	if TenantCanAccess("a", "b") { t.Fatal("cross tenant") }
	if !TenantCanAccess("a", "a") { t.Fatal("same tenant") }
}

func TestHA(t *testing.T) {
	now := time.Now()
	if !FailoverNeeded(Heartbeat{Node: "a", At: now.Add(-time.Minute)}, now, 30*time.Second) { t.Fatal("failover") }
	if RestartBackoff(3) != 8*time.Second { t.Fatal("backoff") }
}

func TestDBConfig(t *testing.T) {
	t.Setenv("DATABASE_URL", "mysql://localhost/db")
	cfg, err := LoadDBConfig()
	if err != nil || cfg.Driver != "mysql" { t.Fatal("db config") }
}
