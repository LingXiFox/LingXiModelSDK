# Performance and Security Audit

## Host measurements

Measured with `./scripts/benchmark.sh` on Apple M5, macOS arm64, on 2026-11-25 at 15:10 UTC (candidate `c717c3e`). Go benchmarks use `-benchmem`. The Gateway benchmark runs parallel requests through the in-process handler to a loopback HTTP upstream.

| Target | Time | Allocations or size |
| --- | ---: | ---: |
| Go Native client initialization | 12.92 ns/op | 56 B/op, 2 allocs/op |
| Go Unified request translation and response normalization | 421.5 ns/op | 1,480 B/op, 19 allocs/op |
| Go Native short SSE fixture parsing | 3.32 µs/fixture, 102.68 MB/s | 66,304 B/op, 10 allocs/op |
| Go Gateway parallel completions | 25.33 µs/op from aggregate wall time | 28,092 B/op, 182 allocs/op |
| Node.js 26 TypeScript translation and normalization | 0.51 µs/op over 10,000 iterations | Process memory unmeasured |
| Python to Rust C ABI translation and normalization | 47.68 µs/op over 5,000 iterations | Process memory unmeasured |
| Python to Rust C ABI incremental frame normalization | 13.65 µs/frame over 30,000 frames | Process memory unmeasured |
| macOS arm64 standalone website binary | — | 9,498,386 bytes |

A separate 60-second, 16-worker loopback load check completed 589,357 requests through a standalone Gateway process. The upstream observed 15 TCP connections. Gateway RSS moved from 11,232 KiB at startup to 23,024 KiB immediately after the run. The process had 10 open entries at startup and 25 after the run, while pooled connections were still warm.

## Long-duration soak

`./scripts/soak.sh 1800` ran on 2026-11-25 for 1,801 seconds against `conformance/soak/soak_server.py`, a loopback upstream that answers every native wire path with paced, protocol-correct frames. Each round drove all nine protocols through a complete request, an incremental stream and a mid-stream cancellation, plus one OpenAI embedding and one Cohere rerank. The driver sampled its own RSS and open descriptors every ten rounds and failed on any unexpected error.

| Metric | Result |
| --- | ---: |
| Rounds | 875 |
| Completions / streams / cancels | 7,875 each |
| Embeddings / reranks | 875 each |
| Failures, including malformed or truncated streams | 0 |
| Upstream requests observed | 25,375 |
| Upstream TCP connections accepted | 257 |
| Driver RSS | 7,872 KiB → 7,968 KiB (+96 KiB) |
| Driver open descriptors | 8 → 8 |

The driver reused connections for sequential requests, so 25,375 requests for 257 accepted connections is the expected reuse pattern rather than a leak. RSS stayed inside a 128 KiB band across the run and descriptors never moved, which rules out the slow accumulation that a buffered or handle-leaking stream path would show.

### Phase 10 re-run

`./scripts/soak.sh 1800` ran again on 2026-12-05 for 1,800.6 seconds after the
Phase 10 changes (stream-completion semantics, the Gemini and Chat Completions
corpora, the gateway rate-limiter bound and the load harness). It is a
regression check, not a new measurement.

| Metric | Result |
| --- | ---: |
| Rounds | 821 |
| Completions / streams / cancels | 7,389 each |
| Embeddings / reranks | 821 each |
| Failures, including malformed or truncated streams | 0 |
| Upstream requests observed | 23,809 |
| Upstream TCP connections accepted | 243 |
| Driver RSS | 7,712 KiB → 7,872 KiB (+160 KiB) |
| Driver open descriptors | 8 → 8 |

### Phase 9 re-run

`./scripts/soak.sh 1800` was re-run on 2026-12-05 for 1,801.1 seconds on the same host after the replay work landed. The Phase 9 changes are test-time only — corpora, importers, the replay server and the binding dumpers add no code to any runtime path — so this run is a regression check rather than a new measurement.

| Metric | Result |
| --- | ---: |
| Rounds | 878 |
| Completions / streams / cancels | 7,902 each |
| Embeddings / reranks | 878 each |
| Failures, including malformed or truncated streams | 0 |
| Upstream requests observed | 25,462 |
| Upstream TCP connections accepted | 254 |
| Driver RSS | 7,664 KiB → 7,760 KiB (+96 KiB) |
| Driver open descriptors | 8 → 8 |

Allocation measurements are per operation. Idle-pool decay, production TLS latency, Linux-host RSS and target-host startup remain unmeasured.

### Agent-shaped load (Phase 10)

`./scripts/agent-load.sh 20` drives an agent turn shape — a completion, an incremental stream read to its first event, a second stream cancelled mid-flight, and a raw HTTP baseline for the same payload — against `conformance/load/load_server.py`, which answers with no pacing and reports its own service time. Results are in [agent-load.json](agent-load.json); 0 failures at every level.

| Concurrency | Requests/s | SDK p50 | SDK p95 | SDK p99 | Raw p50 | SDK overhead p50 | First event p50 | Cancel p50 | RSS KiB | fds |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| 1 | 6,516 | 151 µs | 176 µs | 269 µs | 123 µs | 28 µs | 155 µs | 156 µs | 5,344 → 10,400 | 7 → 10 |
| 8 | 18,777 | 380 µs | 838 µs | 1,147 µs | 335 µs | 45 µs | 384 µs | 386 µs | 5,360 → 16,752 | 7 → 25 |
| 32 | 17,410 | 1,404 µs | 4,704 µs | 6,865 µs | 1,321 µs | 83 µs | 1,422 µs | 1,425 µs | 5,360 → 18,432 | 7 → 71 |
| 128 | 17,113 | 5,157 µs | 20,373 µs | 30,008 µs | 4,992 µs | 165 µs | 5,121 µs | 5,102 µs | 5,360 → 29,248 | 7 → 261 |

Reading these honestly:

- **The upstream is the bottleneck from 8 concurrency upward.** The raw HTTP baseline's own p50 grows from 123 µs to 4,992 µs across the same levels, and throughput plateaus near 17–19k requests/s, so absolute latency and throughput measure the Python mock, not the SDK.
- **The SDK overhead column is the meaningful figure**: the difference between the SDK path and a raw request for the same payload is 28 µs at one worker and 165 µs at 128, which includes LMP translation, normalization and the SDK's own connection pooling.
- **The mock's own service time stays flat** (p50 4–5 µs at every level), so queueing is in the mock's accept path and socket scheduling rather than in its handler.
- **Memory and descriptors scale with the connection pool, not with time**: RSS ends at 10 MB with one worker and 29 MB with 128, and descriptors track the pool (10 → 261). The 30-minute soak above is the long-run growth check.
- Cancellation latency tracks completion latency because the cancel path wakes a blocked reader on the same connection; no level showed a cancel that outlived its request.

## Security controls and evidence

| Area | Implementation and verification |
| --- | --- |
| Public catalog isolation | The public handler exposes catalog and documentation routes. Tests send an inference request and a credential header to public routes and verify rejection. The admin listener is separate. |
| Gateway SSRF | Remote bind requires authentication and a host allowlist. The Gateway rejects credential-bearing or query-bearing base URLs and checks resolved IPs before dialing. Loopback egress is limited to development listeners bound to loopback. |
| Redirects and TLS | Default HTTP clients block redirects for inference. HTTPS is the default for remote targets. Reviewed custom transports and platform SDK policy independently from the core coverage tests. |
| Inference errors | Gateway strips upstream bodies from HTTP and SSE error messages. A mock that echoes the Authorization header verifies the credential stays out of the Gateway response. Native SDK errors may still contain raw provider data by design. |
| Request and response bounds | Gateway requests are limited to 16 MiB. Rust and Go enforce 32 MiB on core inference responses and streams; the C ABI stream handles inherit the same ceiling. Bedrock validates frame lengths and CRCs. Language bindings that own their own HTTP transport enforce the same 32 MiB body limit. |
| Stream lifecycle | Go closes response bodies and propagates client cancellation. The Gateway integration test reads data before the upstream completes, cancels the client, and observes upstream cancellation. TypeScript cancels its reader on early exit. The Rust core delivers events incrementally through `EventStreamHandle`/`LmpStreamHandle`, and the C ABI exposes `lingxi_stream_open/next/cancel/close` with registry-checked handles; `core/tests/stream_incremental.rs` covers early exit, blocked-read cancellation, idle timeout, truncated streams and handle reuse after close. |
| Supply chain | GitHub Actions use pinned refs and read-only repository permissions. Kotlin's existing compiler archive is SHA-256 checked. The release workflow builds Rust with the committed lockfile. Trivy 0.76.2 reported zero findings in the detected manifests (two Cargo lockfiles, three Go modules, and Maven) and in a separate secret scan of tracked files. This scan covers the detected source manifests and tracked content. |