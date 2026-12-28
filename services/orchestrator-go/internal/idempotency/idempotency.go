// Package idempotency: P0 hardening. Same key + same payload replays the
// stored result; same key + different payload is a conflict.
package idempotency

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"sync"
)

var ErrConflict = errors.New("idempotency key reused with different payload")

type Store struct {
	mu      sync.Mutex
	entries map[string]entry
}
type entry struct {
	hash   string
	result string
}

func New() *Store { return &Store{entries: map[string]entry{}} }

func Hash(payload []byte) string {
	sum := sha256.Sum256(payload)
	return hex.EncodeToString(sum[:])
}

// Execute runs fn once per key; replays return the stored result.
func (s *Store) Execute(key string, payload []byte, fn func() (string, error)) (string, bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	h := Hash(payload)
	if e, ok := s.entries[key]; ok {
		if e.hash != h {
			return "", false, ErrConflict
		}
		return e.result, true, nil
	}
	result, err := fn()
	if err != nil {
		return "", false, err
	}
	s.entries[key] = entry{hash: h, result: result}
	return result, false, nil
}
