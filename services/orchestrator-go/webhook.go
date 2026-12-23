package orchestrator

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"sync"
)

// VerifyGitHubSignature mirrors webhook_server.py: HMAC-SHA256 over the
// raw body, fail closed without a secret, constant-time compare.
func VerifyGitHubSignature(secret string, body []byte, signature string) bool {
	if secret == "" || signature == "" {
		return false
	}
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write(body)
	expected := "sha256=" + hex.EncodeToString(mac.Sum(nil))
	return hmac.Equal([]byte(signature), []byte(expected))
}

// ReplayGuard rejects a signature seen before (bounded).
type ReplayGuard struct {
	mu   sync.Mutex
	seen map[string]bool
	max  int
}

func NewReplayGuard(max int) *ReplayGuard {
	if max <= 0 {
		max = 4096
	}
	return &ReplayGuard{seen: map[string]bool{}, max: max}
}

func (g *ReplayGuard) Check(signature string) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.seen[signature] {
		return false
	}
	if len(g.seen) >= g.max {
		g.seen = map[string]bool{}
	}
	g.seen[signature] = true
	return true
}

// WebhookHandler serves POST /webhook/github with signature verification.
func WebhookHandler(secret string, guard *ReplayGuard, onEvent func(eventType string, payload map[string]any)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(io.LimitReader(r.Body, 1<<20))
		if err != nil {
			http.Error(w, `{"error":"bad body"}`, http.StatusBadRequest)
			return
		}
		signature := r.Header.Get("X-Hub-Signature-256")
		if !VerifyGitHubSignature(secret, body, signature) {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnauthorized)
			w.Write([]byte(`{"error":"invalid webhook signature"}`))
			return
		}
		if guard != nil && !guard.Check(signature) {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusConflict)
			w.Write([]byte(`{"error":"replayed webhook"}`))
			return
		}
		var payload map[string]any
		_ = json.Unmarshal(body, &payload)
		if onEvent != nil {
			onEvent(r.Header.Get("X-GitHub-Event"), payload)
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"ok":true}`))
	}
}
