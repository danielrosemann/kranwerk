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

	mux.HandleFunc("GET /wild", func(w http.ResponseWriter, r *http.Request) {
		now := time.Now().UTC()
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]any{
			"moon_phase": orchestrator.MoonPhase(now),
			"moon_gate_allows_deploy": orchestrator.MoonGateAllows(now),
			"solar_scale_hint": orchestrator.SolarScaleHint(now.Hour()),
			"karma_freeze_at_3_failures": orchestrator.KarmaFreeze(3),
			"canary_percent_at_99": orchestrator.ButterflyCanary(0.99),
			"tetris_bins_example": orchestrator.TetrisPacking([]int{6, 6, 4, 4}, 10),
			"r2_health": orchestrator.R2Health(map[string]bool{"api": true}),
		})
	})

	log.Printf("orchestrator-go listening on :%s", port)
	log.Fatal(http.ListenAndServe(":"+port, mux))
}
