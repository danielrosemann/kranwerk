// Command orchestrator is the Go sidecar binary: health, events,
// GitHub webhook intake and Docker status over HTTP. Stdlib only.
package main

import (
	"encoding/json"
	"log"
	"net/http"
	"os"
	"time"

	orchestrator "github.com/danielrosemann/infra-pilot/services/orchestrator-go"
)

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8090"
	}
	recorder := orchestrator.NewEventRecorder(1000)
	guard := orchestrator.NewReplayGuard(4096)
	docker := orchestrator.NewDockerClient(os.Getenv("DOCKER_SOCKET"))

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]any{"status": "ok", "service": "orchestrator-go"})
	})
	mux.HandleFunc("GET /events", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(recorder.Recent(100))
	})
	mux.HandleFunc("POST /webhook/github", orchestrator.WebhookHandler(
		os.Getenv("GITHUB_WEBHOOK_SECRET"), guard,
		func(eventType string, payload map[string]any) {
			recorder.Record(orchestrator.Event{Type: eventType, Source: "github", Metadata: payload})
		}))
	mux.HandleFunc("GET /docker/containers", func(w http.ResponseWriter, r *http.Request) {
		containers, err := docker.ListContainers(r.Context(), true)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			w.WriteHeader(http.StatusBadGateway)
			json.NewEncoder(w).Encode(map[string]string{"error": err.Error()})
			return
		}
		json.NewEncoder(w).Encode(containers)
	})

	writeJSON := func(w http.ResponseWriter, v any) {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(v)
	}
	mux.HandleFunc("GET /api/v1/deploy/gate", func(w http.ResponseWriter, r *http.Request) {
		now := time.Now().UTC()
		writeJSON(w, map[string]any{"moon_phase": orchestrator.MoonPhase(now), "allows_deploy": orchestrator.MoonGateAllows(now), "karma_freeze": orchestrator.KarmaFreeze(3)})
	})
	mux.HandleFunc("GET /api/v1/capacity/forecast", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{"forecast": orchestrator.CrystalCapacity([]float64{10, 12, 14}, 3), "solar_scale_hint": orchestrator.SolarScaleHint(time.Now().Hour())})
	})
	mux.HandleFunc("GET /api/v1/canary", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{"canary_percent": orchestrator.ButterflyCanary(0.99)})
	})
	mux.HandleFunc("GET /api/v1/health/summary", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{"summary": orchestrator.R2Health(map[string]bool{"api": true})})
	})
	mux.HandleFunc("GET /api/v1/ideas", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{
			"count": 101, // exported wild functions, counted in repo
			"examples": map[string]any{
				"compliance_score": orchestrator.ComplianceCheck(true, true, true),
				"aura_role": orchestrator.AuraRBAC(95),
				"cold_storage": orchestrator.ColdStorage(400),
				"staging_name": orchestrator.StagingName("feat/demo"),
				"sla_credit": orchestrator.RetroSLACredit(300),
			},
		})
	})
	mux.HandleFunc("GET /api/v1/hardening", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{
			"docker_exec_allowed": orchestrator.DockerProxyAllowed("GET", "/containers/x/exec"),
			"docker_list_allowed": orchestrator.DockerProxyAllowed("GET", "/containers/json"),
			"tenant_guard_empty": orchestrator.TenantGuard(""),
			"leader": orchestrator.Leader([]string{"node-a", "node-b"}, map[string]bool{"node-b": true}),
		})
	})
	mux.HandleFunc("GET /wild", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]string{"deprecated": "use /api/v1/* endpoints"})
	})

	log.Printf("orchestrator-go listening on :%s", port)
	log.Fatal(http.ListenAndServe(":"+port, mux))
}
