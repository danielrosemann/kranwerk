// Package orchestrator is the Go port of orchestrator-agent modules,
// one part at a time. Part 1: rate limiting, feature flags, deploy freeze.
package orchestrator

import (
	"math"
	"sync"
	"time"
)

type Strategy int

const (
	TokenBucket Strategy = iota
	SlidingWindow
	FixedWindow
)

type RateLimitConfig struct {
	Requests         int
	WindowSeconds    int
	Strategy         Strategy
	BurstSize        int
	ConcurrencyLimit int
	MaxKeys          int
}

func DefaultRateLimitConfig() RateLimitConfig {
	return RateLimitConfig{Requests: 100, WindowSeconds: 60, Strategy: SlidingWindow, BurstSize: 20, ConcurrencyLimit: 10, MaxKeys: 4096}
}

type bucket struct {
	tokens     float64
	capacity   float64
	refillRate float64
	lastRefill time.Time
	hits       []time.Time
	windowStart time.Time
	count      int
}

type RateLimiter struct {
	mu      sync.Mutex
	config  RateLimitConfig
	buckets map[string]*bucket
	order   []string
}

func NewRateLimiter(config RateLimitConfig) *RateLimiter {
	if config.MaxKeys <= 0 {
		config.MaxKeys = 4096
	}
	return &RateLimiter{config: config, buckets: map[string]*bucket{}}
}

func (r *RateLimiter) getBucket(key string, now time.Time) *bucket {
	if b, ok := r.buckets[key]; ok {
		return b
	}
	if len(r.buckets) >= r.config.MaxKeys && len(r.order) > 0 {
		delete(r.buckets, r.order[0])
		r.order = r.order[1:]
	}
	capacity := float64(r.config.Requests + r.config.BurstSize)
	b := &bucket{tokens: capacity, capacity: capacity, refillRate: float64(r.config.Requests) / float64(r.config.WindowSeconds), lastRefill: now, windowStart: now}
	r.buckets[key] = b
	r.order = append(r.order, key)
	return b
}

// Allow reports whether one request for key may proceed at time now.
func (r *RateLimiter) Allow(key string, now time.Time) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	b := r.getBucket(key, now)
	switch r.config.Strategy {
	case TokenBucket:
		elapsed := math.Max(0, now.Sub(b.lastRefill).Seconds())
		b.tokens = math.Min(b.capacity, b.tokens+elapsed*b.refillRate)
		b.lastRefill = now
		if b.tokens >= 1 {
			b.tokens--
			return true
		}
		return false
	case FixedWindow:
		if now.Sub(b.windowStart) >= time.Duration(r.config.WindowSeconds)*time.Second {
			b.windowStart = now
			b.count = 0
		}
		if b.count < r.config.Requests {
			b.count++
			return true
		}
		return false
	default: // SlidingWindow
		cutoff := now.Add(-time.Duration(r.config.WindowSeconds) * time.Second)
		kept := b.hits[:0]
		for _, hit := range b.hits {
			if hit.After(cutoff) {
				kept = append(kept, hit)
			}
		}
		b.hits = kept
		if len(b.hits) < r.config.Requests {
			b.hits = append(b.hits, now)
			return true
		}
		return false
	}
}
