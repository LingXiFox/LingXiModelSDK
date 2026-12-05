package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

var cgnatRange = func() *net.IPNet {
	_, n, _ := net.ParseCIDR("100.64.0.0/10")
	return n
}()

// IsPrivateOrReservedIP returns true for loopback, RFC1918, link-local/metadata, ULA, CGNAT, and multicast IPs.
func IsPrivateOrReservedIP(ip net.IP) bool {
	if ip == nil {
		return true
	}
	return ip.IsLoopback() ||
		ip.IsPrivate() ||
		ip.IsLinkLocalUnicast() ||
		ip.IsLinkLocalMulticast() ||
		ip.IsMulticast() ||
		ip.IsUnspecified() ||
		cgnatRange.Contains(ip)
}

// NewSafeHTTPClient builds an HTTP client that blocks redirects and validates dialed IPs against SSRF.
func NewSafeHTTPClient(allowLoopback bool) *http.Client {
	dialer := &net.Dialer{Timeout: 10 * time.Second, KeepAlive: 30 * time.Second}
	tr := &http.Transport{
		MaxIdleConns:        128,
		MaxIdleConnsPerHost: 32,
		IdleConnTimeout:     90 * time.Second,
		DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			host, port, err := net.SplitHostPort(addr)
			if err != nil {
				return nil, err
			}
			ips, err := net.DefaultResolver.LookupIP(ctx, "ip", host)
			if err != nil {
				return nil, err
			}
			for _, ip := range ips {
				if allowLoopback && ip.IsLoopback() {
					continue
				}
				if IsPrivateOrReservedIP(ip) {
					return nil, fmt.Errorf("SSRF blocked dial to reserved IP %s (%s)", ip.String(), host)
				}
			}
			if len(ips) == 0 {
				return nil, errors.New("no addresses returned for upstream")
			}
			return dialer.DialContext(ctx, network, net.JoinHostPort(ips[0].String(), port))
		},
	}
	return &http.Client{
		Timeout:   60 * time.Second,
		Transport: tr,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

// RedactSecret masks API keys and bearer tokens before logging or error emission.
func RedactSecret(s string) string {
	if len(s) <= 8 {
		return "***"
	}
	return s[:4] + "..." + s[len(s)-2:]
}

func isLoopbackAddr(addr string) bool {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		host = addr
	}
	host = strings.Trim(host, "[]")
	if strings.EqualFold(host, "localhost") {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

// ValidateStartupSecurity enforces fail-closed security for non-loopback binds.
func ValidateStartupSecurity(listenAddr, authToken string, allowHosts []string) error {
	if isLoopbackAddr(listenAddr) {
		return nil
	}
	if strings.TrimSpace(authToken) == "" {
		return errors.New("non-loopback listen address requires -auth-token")
	}
	if len(allowHosts) == 0 {
		return errors.New("non-loopback listen address requires -allow-hosts egress allowlist")
	}
	return nil
}

// CheckEgressAllowed prevents arbitrary URL proxying / SSRF.
func CheckEgressAllowed(rawURL string, allowHosts []string, allowLoopbackEgress bool) error {
	u, err := url.Parse(rawURL)
	if err != nil || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" {
		return errors.New("invalid egress base URL")
	}
	host := strings.ToLower(u.Hostname())
	if allowLoopbackEgress && (host == "127.0.0.1" || host == "localhost" || host == "::1") {
		return nil
	}
	if ip := net.ParseIP(host); ip != nil && IsPrivateOrReservedIP(ip) {
		return fmt.Errorf("egress IP %q blocked (private/reserved/metadata)", host)
	}
	if len(allowHosts) == 0 {
		// When allowHosts is empty on loopback dev mode, only HTTPS registry endpoints are permitted
		// unless allowLoopbackEgress was explicitly enabled.
		if u.Scheme != "https" {
			return fmt.Errorf("egress host %q blocked (non-HTTPS without allowlist)", host)
		}
		return nil
	}
	for _, allowed := range allowHosts {
		a := strings.ToLower(strings.TrimSpace(allowed))
		if a == "" {
			continue
		}
		if host == a || (strings.HasPrefix(a, "*.") && strings.HasSuffix(host, a[1:])) {
			return nil
		}
	}
	return fmt.Errorf("egress host %q is not in -allow-hosts", host)
}

type bucket struct {
	tokens float64
	last   time.Time
}

// TokenBucketLimiter implements per-key rate limiting.
//
// The peer table is bounded: keys idle for longer than idleTTL are swept, and
// the table never exceeds maxPeers because the least recently used key is
// evicted. Without that bound a client that rotates source addresses grows the
// map for the lifetime of the process, which is a memory-exhaustion path rather
// than a rate limit.
type TokenBucketLimiter struct {
	rps      float64
	burst    float64
	idleTTL  time.Duration
	maxPeers int
	mu       sync.Mutex
	peers    map[string]*bucket
	calls    uint64
}

const (
	defaultIdleTTL  = 10 * time.Minute
	defaultMaxPeers = 4096
	sweepInterval   = 1024
)

func NewTokenBucketLimiter(rps, burst float64) *TokenBucketLimiter {
	if rps <= 0 {
		rps = 20
	}
	if burst < 1 {
		burst = 40
	}
	return &TokenBucketLimiter{
		rps:      rps,
		burst:    burst,
		idleTTL:  defaultIdleTTL,
		maxPeers: defaultMaxPeers,
		peers:    make(map[string]*bucket),
	}
}

func (l *TokenBucketLimiter) Allow(key string) bool {
	now := time.Now()
	l.mu.Lock()
	defer l.mu.Unlock()
	l.calls++
	if l.calls%sweepInterval == 0 || len(l.peers) > l.maxPeers {
		l.sweepLocked(now)
	}
	b, ok := l.peers[key]
	if !ok {
		if len(l.peers) >= l.maxPeers {
			l.evictOldestLocked()
		}
		l.peers[key] = &bucket{tokens: l.burst - 1, last: now}
		return true
	}
	elapsed := now.Sub(b.last).Seconds()
	b.last = now
	b.tokens += elapsed * l.rps
	if b.tokens > l.burst {
		b.tokens = l.burst
	}
	if b.tokens < 1 {
		return false
	}
	b.tokens -= 1
	return true
}

func (l *TokenBucketLimiter) sweepLocked(now time.Time) {
	for key, b := range l.peers {
		if now.Sub(b.last) > l.idleTTL {
			delete(l.peers, key)
		}
	}
}

func (l *TokenBucketLimiter) evictOldestLocked() {
	oldestKey := ""
	var oldest time.Time
	for key, b := range l.peers {
		if oldestKey == "" || b.last.Before(oldest) {
			oldestKey, oldest = key, b.last
		}
	}
	if oldestKey != "" {
		delete(l.peers, oldestKey)
	}
}

// Peers reports how many keys are currently tracked, for diagnostics and tests.
func (l *TokenBucketLimiter) Peers() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.peers)
}

// SetIdleTTL overrides the idle window; used by tests to exercise sweeping.
func (l *TokenBucketLimiter) SetIdleTTL(ttl time.Duration) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.idleTTL = ttl
}

func clientKey(r *http.Request) string {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	return host
}
