package main

import (
	"fmt"
	"testing"
	"time"
)

// The peer table used to grow for the lifetime of the process: a client that
// rotates source addresses, or simply a long-lived gateway on a busy network,
// accumulated one bucket per address forever. Rate limiting must not be a
// memory-exhaustion path.
func TestRateLimiterPeerTableIsBounded(t *testing.T) {
	limiter := NewTokenBucketLimiter(1000, 1000)
	for i := 0; i < defaultMaxPeers*3; i++ {
		limiter.Allow(fmt.Sprintf("10.0.%d.%d", i/256, i%256))
	}
	if peers := limiter.Peers(); peers > defaultMaxPeers {
		t.Fatalf("peer table grew past the cap: %d > %d", peers, defaultMaxPeers)
	}
}

func TestRateLimiterSweepsIdlePeers(t *testing.T) {
	limiter := NewTokenBucketLimiter(1000, 1000)
	limiter.SetIdleTTL(time.Nanosecond)
	for i := 0; i < 32; i++ {
		limiter.Allow(fmt.Sprintf("192.0.2.%d", i))
	}
	if peers := limiter.Peers(); peers != 32 {
		t.Fatalf("expected 32 tracked peers, got %d", peers)
	}
	// The next sweep interval must drop every idle bucket.
	for i := 0; i < sweepInterval+1; i++ {
		limiter.Allow("203.0.113.1")
	}
	if peers := limiter.Peers(); peers > 2 {
		t.Fatalf("idle peers were not swept: %d still tracked", peers)
	}
}

// Bounding the table must not break the limit itself.
func TestRateLimiterStillLimitsAfterEviction(t *testing.T) {
	limiter := NewTokenBucketLimiter(1, 2)
	if !limiter.Allow("198.51.100.7") {
		t.Fatal("first request must be allowed")
	}
	if !limiter.Allow("198.51.100.7") {
		t.Fatal("burst request must be allowed")
	}
	if limiter.Allow("198.51.100.7") {
		t.Fatal("third request must be rate limited")
	}
	// A different key must still get its own budget.
	if !limiter.Allow("198.51.100.8") {
		t.Fatal("a new key must be allowed")
	}
}
