// Command orchestrator is the Go sidecar binary: health, events,
// GitHub webhook intake and Docker status over HTTP. Stdlib only.
package main

import (
	"encoding/json"
	"log"
	"net/http"
	"os"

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

	log.Printf("orchestrator-go listening on :%s", port)
	log.Fatal(http.ListenAndServe(":"+port, mux))
}
