# LingXiModelSDK 2.0 Roadmap

LingXiModelSDK 2.0 evolves the repository from a single-language Swift model catalog package into a cross-language, cross-provider AI infrastructure monorepo under the MIT license.

## Architectural Invariants

1. **Three independent parallel entry points**:
   - **Model Catalog**: read-only model & provider metadata (`models.json` schema 2.0).
   - **Native Provider**: direct upstream communication using each provider's native protocol, payloads, and streaming events.
   - **Unified Provider**: opt-in normalized LingXi Model Protocol (LMP) with explicit unsupported-feature errors (no silent downgrade).
2. **In-process by default**: SDKs connect directly to upstream providers from the caller's process. HTTP Gateway is an optional, self-hosted subsystem.
3. **Evidence-based support claims**: upstream npm package names or catalog presence never imply protocol compatibility.

---

## Phase 1: Go Website Refactor (`website/`) — Completed (on `rewrite/2.0`)

- Replace static HTML + Tailwind CDN + Python `sync-models.py` with a single-binary Go 1.23+ server (`CGO_ENABLED=0`, stdlib only, `go:embed`).
- Preserve `/models.json`, `/publication.json`, schema `2.0`, ETag/`Last-Modified` conditional requests, CORS, ICP/MPS filing numbers, links, and original `beian-icon.png`.
- Add `/healthz`, `/sdk`, `/protocols`, `/providers`, modular templates, minimalist line-art UI, persistent atomic sync, shrink guard, `-check`, `-sync-once`, `SIGHUP` reload, and optional loopback admin sync.
- Provide systemd & Caddy snippet deployment templates (`website/deploy/`). Production switch requires explicit approval.

## Phase 2: Multi-Language Model Catalog SDK (`sdk/`, `schemas/`, `conformance/`) — Tier 1 Implemented

- Froze language-neutral catalog specification (`specs/catalog-v2.md`), JSON Schemas (`schemas/catalog-v2.schema.json`, `schemas/publication-v2.schema.json`), and shared conformance fixtures (`conformance/catalog/`).
- Implemented and conformance-tested all 6 Tier-1 native Catalog SDKs:
  - **Swift** (`Sources/LingXiModelSDK/`, root `Package.swift` backward-compatible)
  - **Go** (`sdk/go/`, zero external dependencies)
  - **Python** (`sdk/python/`, zero external dependencies)
  - **TypeScript / JavaScript** (`sdk/typescript/`, zero external dependencies)
  - **Rust** (`sdk/rust/`, minimal `serde`/`serde_json`/`reqwest` deps)
  - **Java** (`sdk/java/`, zero external dependencies, JDK 22+ for the FFM bridge)
- **Tier 2** (pending): C#, Kotlin, C++, Dart.

## Phase 3: Provider Registry & Native Provider Clients (`registry/`, `core/`, `sdk/`) — Tier 1 Implemented

- Defined declarative registry & native wire specifications (`specs/provider-registry-v1.md`, `specs/native-provider-v1.md`, `schemas/provider-registry-v1.schema.json`).
- Built declarative registry (`registry/curated/*.json`, `registry/scripts/classify_catalog.py`, `registry/registry.json`) covering 326 catalog providers without ever inferring protocol compatibility from upstream `npm` package names.
- Implemented Native Provider clients (`core/` Rust, `sdk/go/native/`, `sdk/typescript/src/native/`) preserving native payloads, extensions, error bodies, and raw SSE events for all 4 Tier-1 protocols:
  - OpenAI Chat Completions, OpenAI Responses, Anthropic Messages, Google Gemini (all `Mock Tested` via `conformance/native/`).
- **Tier 2 protocols** (pending): AWS Bedrock, Google Vertex AI, Azure OpenAI, Ollama, Cohere.

## Phase 4: Unified Protocol Abstraction (`core/`, `specs/`, `conformance/`) — Implemented (Mock Tested)

- Froze **LingXi Model Protocol (LMP v1.0)** specification & schema (`specs/lmp-v1.md`, `schemas/lmp-v1.schema.json`) and evaluated multi-language bindings (`docs/bindings-evaluation.md`).
- Implemented bidirectional LMP adapters, explicit `UnsupportedFeature` guards, prompt cache/reasoning usage extraction, streaming normalization, and C ABI (`core/src/lmp/`, `core/src/ffi.rs`, `core/include/lingxi_core.h`).
- Implemented parallel native Go (`sdk/go/unified/`) and browser/Node TypeScript (`@lingxifox/model-sdk/unified`) clients verified against `conformance/lmp/expectations.json`.

## Phase 5: Optional Unified HTTP Gateway (`gateway/`) — Implemented (Mock Tested)

- Defined Gateway contract & security model (`specs/gateway-v1.md`).
- Implemented standalone Go 1.23+ HTTP/SSE gateway (`gateway/`, zero third-party dependencies):
  - Endpoints: `/v1/healthz`, `/v1/lmp/complete`, `/v1/lmp/stream`, `/v1/diagnostics/connect`.
  - Security: loopback bind by default, fail-closed mandatory Bearer auth + `-allow-hosts` egress allowlist for remote binds, SSRF protection, 16 MiB bounded requests, per-client token-bucket rate limiting, and zero credential/body logging.

## Phase 6: Conformance, Support Evidence & Release Automation (`conformance/`, `docs/`, `scripts/`) — Implemented

- Added evidence-backed support matrix (`conformance/evidence/support-matrix.json`, `scripts/generate-support-report.py`, `docs/support-matrix.md`) and embedded `website/static/provider-status.json` into the website `/providers` page.
- Added standalone protocol mock server (`conformance/mock-server/server.py`) and opt-in live verification script (`scripts/live-verify.sh`).
- Added full monorepo verification runner (`scripts/test-all.sh`), release checklist (`docs/publishing.md`), and manual `workflow_dispatch` release binary workflow (`.github/workflows/release-artifacts.yml`).

## Phase 7: Full Audit and `2.0.0-alpha.1` Candidate — Audited, with Remaining Coverage Gaps

- Ten language directories or targets build in CI. The [feature matrix](docs/feature-matrix.md) identifies each public surface and the capabilities covered by tests.
- Rust, Go and TypeScript share wire fixtures for Bedrock binary streaming, Gemini signed parallel tool replay, and model catalog decoding. Python and C++ can use the Rust C ABI.
- The registry distinguishes catalog discovery from protocol compatibility and validates evidence at the provider and protocol levels. Azure and Vertex require configured resource endpoints.
- The standalone website retains its public catalog APIs, synchronizer, and filing metadata. SDK, provider, protocol, and Gateway pages describe the alpha coverage.
- See the [Phase 7 audit](docs/phase-7-audit.md), [benchmarks](docs/performance-security-audit.md), and [alpha staging runbook](docs/release-2.0.0-alpha.1.md).

### Remaining Acceptance Work (superseded by Phase 8)

- ~~Complete catalog parity in C#, Kotlin, C++, and Dart. Complete native and LMP parity across all language bindings, including cancellation and incremental delivery.~~ Done in Phase 8.
- ~~Expand Agent conformance to all protocols and languages, including build-time browser checks, unsupported-feature errors, long soak tests, and provider-specific opaque state.~~ Done in Phase 8.
- Run credentialed provider verification and record the exact capabilities exercised. Run target-host performance and deployment acceptance after approval. Credentials are still unavailable; see Phase 8.
- Obtain separate approval for production cutover, external package publication, and formal Git tags or Releases. Still open.

## Phase 8: Honest Cross-Language Coverage — Implemented (mock tested, credentials pending)

The goal of this phase was not more languages or protocols. It was to make the ten language SDKs and nine protocols that already existed actually work, with one implementation of every wire rule instead of ten drifting copies.

### Incremental streaming (`core/`)

- `EventStreamHandle` replaces buffered collection for every protocol: SSE, NDJSON and the binary Amazon Event Stream all decode incrementally behind one consumer-driven `next_event()` pull. Backpressure comes from the caller, not from a buffer.
- Per-chunk idle timeout (default 120 s) instead of a whole-body request timeout, so a long Bedrock stream is not killed by its own duration. The 32 MiB ceiling still applies to total bytes.
- Cooperative cancellation through an `AtomicBool` plus `tokio::sync::Notify`, so `cancel()` interrupts a read that is already blocked in the socket. Buffered APIs (`stream`, `request_stream`) are thin wrappers over the same handle, so parsing exists once.
- The C ABI exposes `lingxi_stream_open/next/cancel/close/last_error`; handles are registry-checked ids, never raw pointers, so a stale handle is rejected instead of dereferenced. A normalizer session API (`lingxi_lmp_normalizer_open/push/finish/close`) lets a host that owns its own HTTP transport normalize one frame at a time without running Tokio inside its event loop.

### Ten SDKs on one core (`sdk/`)

- Every language now reaches the same translation, normalization and wire-target logic: Swift, Python, Java, C#, Kotlin, C++, Dart through the Rust core (FFM, ctypes, P/Invoke, `dart:ffi`, direct link), Go and TypeScript through their own ports of the same rules, checked against shared fixtures.
- Removed the fabricated results: the Swift unified client no longer returns a hard-coded response, and the Java, C#, Kotlin and Dart unified clients no longer return raw provider JSON while claiming to be LMP.
- Catalog parity completed in C#, Kotlin, C++ and Dart: full schema decoding, natural ordering, search and filters, offline cache with ETag/`If-None-Match`, 304 revalidation and stale fallback.

### Shared agent conformance (`conformance/agent/`)

- One corpus for all nine protocols: 27 request translations, 9 normalized responses, 9 streamed frame sets (including the binary Bedrock event stream) and 7 declared unsupported cases.
- Covers multi-turn tool loops, parallel tool calls, streamed tool-argument assembly, Anthropic thinking signatures, Gemini `thoughtSignature`, OpenAI Responses reasoning replay, prompt cache accounting, multimodal input, exact usage, structured output, mid-flight cancellation and typed unsupported-feature errors.
- Replayed by Rust, Go and TypeScript test suites; the other seven languages reach the same normalizers through the core.

### Evidence, load and packaging

- 30-minute loopback soak (`./scripts/soak.sh`, `conformance/soak/soak_server.py`, `core/examples/soak.rs`): 875 rounds, 7,875 completions, 7,875 incremental streams, 7,875 mid-stream cancellations, 875 embeddings and 875 reranks, 0 failures, RSS 7,872 KiB → 7,968 KiB and descriptors 8 → 8. The numbers are recorded in the [performance audit](docs/performance-security-audit.md).
- TypeScript Catalog, Native and Unified entry points executed inside headless Chrome (`sdk/typescript/tests/browser_check.mjs`), gated in CI and skipped cleanly when no browser binary is present.
- Every distributable artifact was packed, installed into an empty project and exercised: npm tarball, Python wheel, NuGet package, Java and Kotlin JARs, a CMake package, a Dart `path` dependency, and both Rust crates.

### Workflow results

Candidate [`69e7e47`](https://github.com/LingXiFox/LingXiModelSDK/commit/69e7e47) passed all six push workflows. The path-filtered workflows were dispatched against the same commit.

| Workflow | Result |
| --- | --- |
| All 10 SDKs & Agent Conformance | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646352472) |
| Catalog SDKs | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646352653) |
| Native Providers | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646904710) |
| Unified LMP | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646913144) |
| Gateway | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646923013) |
| Website | [Passed](https://github.com/LingXiFox/LingXiModelSDK/actions/runs/45646930404) |

The first push of the phase exposed three workflow defects rather than SDK defects: the C++ loopback harness suppressed SIGPIPE with a BSD-only `SO_NOSIGPIPE`, the Swift job pinned a `dtolnay/rust-toolchain` commit that no longer resolves, and the catalog workflow still compiled `sdk/java` with JDK 21 after the FFM bridge made 22 the real floor. Each was fixed in `f6b2459` and `69e7e47` and re-run to green. The Swift job in the catalog workflow now builds the Rust core instead of assuming a prebuilt library, and the Java job compiles with the JDK version the FFM bridge needs.

### What this phase did not do

- No provider credential was available, so the nine credentialed probes reported `[SKIP]` and no provider moved to `live_verified`. Mock-tested capabilities were not upgraded.
- Browser execution was checked in Chrome only; Safari and Firefox are unverified.
- The Gateway was not re-benchmarked or redeployed, and no package was published to a public registry.

### Remaining Acceptance Work (Phase 8 end state)

- Credentialed provider verification: run `./scripts/live-verify.sh` with real keys and record per-protocol, per-capability `PASS` lines. Until then no provider may be promoted to `live_verified`.
- Browser execution beyond Chrome: Safari and Firefox are untested for the TypeScript Catalog, Native and Unified entry points.
- Target-host performance and deployment acceptance, plus RSS and descriptor behaviour on a Linux host (the soak ran on macOS arm64).
- Explicit approval for production cutover, public package publication and formal Git tags or Releases.
---

## Phase 9: Real-world Session Replay & Release Qualification — Implemented

Offline replay of real agent-harness traffic is now the primary protocol acceptance mechanism. Credentialed live verification remains an optional supplement; nothing in this phase needs an API key, network access or quota. Details and gaps are in [docs/replay-qualification.md](docs/replay-qualification.md).

### Corpora and evidence classes

Six corpora, 38 turns, under `conformance/replay/corpora/`, indexed by `conformance/replay/index.json` with evidence class, provenance, completeness, capabilities, content hash and byte count.

| Corpus | Protocol | Class | Source |
| --- | --- | --- | --- |
| `anthropic-claude-code-wire` | `anthropic_messages` | `wire_replay` | Claude Code 2.1.317 session capture |
| `openai-codex-session` | `openai_responses` | `session_replay` | Codex 0.166.0-alpha.6 rollout log |
| `openai-opencode-session` | `openai_responses` | `session_replay` | OpenCode session store |
| three `-stream` variants | both protocols | `synthetic_mock` | spec-derived frames over the recorded responses |

`wire_replay` (real provider response objects), `session_replay` (harness-normalized records) and `synthetic_mock` (spec-derived) are kept strictly separate, and `conformance/replay/validate.py` refuses combinations that would overstate the evidence. A session record is never re-serialized into provider JSON and presented as wire traffic.

### Independent expectations

`conformance/replay/importers/reference.py` models LMP translation, normalization and stream reassembly from `specs/lmp-v1.md`, sharing no code with the implementation under test. Every importer cross-checks its rebuilt payload against it and aborts on disagreement. That caught three real defects during construction: a dropped reasoning summary, a cache-write counter reported as `0` where the provider reported nothing, and an orphan tool result left behind by a dropped tool call. Validating the reference stream model against the existing `conformance/agent/expectations.json` caught two more.

### Framework and language coverage

`conformance/replay/server/replay_server.py` serves a corpus over loopback with non-streaming JSON, SSE, NDJSON and Amazon Event Stream framing, multi-turn request matching, and deterministic fault injection (fixed or seeded chunking, delay, abrupt disconnect, mid-character truncation).

All ten SDKs replay the same corpus: `core/tests/replay.rs` (including the HTTP replay server), `sdk/go/unified/replay_test.go`, `sdk/typescript/tests/replay.test.ts`, `sdk/python/tests/test_replay.py`, and the seven FFI bindings through one shared driver at `conformance/replay/bindings/run.py`. Adding `normalizeStreamEvents` to the Swift binding was required: `RustCore` had no stream-normalization entry point at all.

### Evidence tiers

`session_replay_verified` and `replay_verified` were added between `mock_tested` and `live_verified`, tracked per protocol. `anthropic`/`anthropic_messages` is `replay_verified`; `openai`/`openai_responses` is `session_replay_verified` while `openai_chat_completions` stays `mock_tested`. No other provider was promoted — including every other OpenAI-compatible provider. The generator fails if a provider's status is not its highest protocol tier, if a corpus hash does not match the index, or if a tier is claimed without the matching evidence class.

### Privacy

Importers strip credentials, authorization headers, cookies, account identifiers, file paths and free text; free text becomes same-length neutral filler, opaque signatures become length-preserving placeholders, and cross-turn identifiers go through one stable mapping table. Raw harness directories are git-ignored; only redacted corpora are committed. Signature handling is therefore asserted as shape and roundtrip only.

### What this phase did not do

- No harness on the source host retained HTTP headers or raw SSE bytes, so transport framing is exercised against spec-derived frames and is never claimed as captured traffic.
- Gemini, Vertex, Bedrock, Azure, Ollama and Cohere have no real corpus; the Antigravity CLI stores raw protobuf step payloads that could not be decoded into Gemini wire records. They stay at `mock_tested`.
- Codex `custom_tool_call` items are a documented coverage gap, and cache-write counters are unasserted because the Responses envelope has no field for them.
- Browser execution was re-checked in Chrome only (16 checks). Firefox is not installed on this host and Safari cannot be driven headlessly, so both remain unverified.
- Linux execution is covered by CI, not by this macOS host.

---

## Phase 10: Release Candidate Hardening & Final Acceptance — Implemented

The persistent ledger with per-task status, evidence and commits is
[docs/phase-10-tasks.md](docs/phase-10-tasks.md). This section summarises what
changed and what is still blocked.

### Defects found and fixed

| Defect | Severity | Regression test |
| --- | --- | --- |
| A stream that ended without the protocol's terminal frame was normalized into a clean `message_end` | release-blocking | `core/tests/stream_completion.rs`, `sdk/go/unified/stream_completion_test.go`, `sdk/typescript/tests/stream_completion.test.ts` |
| Gemini recorded `finishReason` but never marked the stream terminal | release-blocking | same suites |
| Bedrock's trailing `metadata` usage frame was dropped by the streaming reader | release-blocking | same suites |
| An explicitly reported all-zero usage was suppressed | correctness | same suites |
| Chat Completions reported `total_tokens` 0 when the provider omitted it | correctness | same suites |
| The Gateway rate limiter's per-client table grew for the process lifetime | security | `gateway/ratelimit_test.go` |
| The OpenCode importer wrote unredacted raw session records into a committed corpus | privacy | `conformance/replay/validate.py` privacy scan |
| A corpus claimed `unicode_multibyte` with no non-ASCII content | evidence honesty | `conformance/replay/validate.py` capability check |
| The Swift binding had no stream-normalization entry point | API completeness | `conformance/replay/bindings/Dump.swift` |

### Corpus and evidence

Nine corpora, 50 turns. Real Gemini traffic came from the Antigravity CLI's
plain-JSON transcripts after its protobuf trajectory database proved
undecodable, and real Chat Completions traffic from a relay's session store.
`anthropic` / `anthropic_messages` is `replay_verified`; `openai` /
`openai_responses` is `session_replay_verified`; `openai_chat_completions` stays
`mock_tested` and no other OpenAI-compatible provider was promoted.

### Acceptance added

- `scripts/verify-distribution.sh` installs every candidate artifact into an
  empty project and runs eight public-API checks plus a downstream agent loop.
- `scripts/agent-load.sh` measures 1 / 8 / 32 / 128 concurrency with a raw HTTP
  baseline, so SDK overhead is a difference rather than an assumption.
- `scripts/verify-release-metadata.py` gates version consistency, licence
  declarations, artifact checksums and a CycloneDX SBOM.
- `cross-platform.yml` adds Linux arm64, Windows x86_64 and a three-engine
  browser matrix; Chromium and WebKit pass 17 checks each on the build host.

### Superseded from Phase 8

- "Browser execution beyond Chrome" is now Chromium plus Playwright WebKit;
  native Safari is still unverified and Firefox could not run on the macOS build
  host, so it is covered by the Linux matrix.
- The Phase 8 artifact checks were manual and covered two calls per language;
  `scripts/verify-distribution.sh` replaces them with eight automated checks.

### Still blocked

- Credentialed provider verification: no key was available, so `live_verified`
  remains 0 and nothing may be promoted on live evidence.
- Ollama, Vertex AI, Bedrock, Azure OpenAI and Cohere have no real corpus: no
  harness on the build host speaks them.
- Multimodal replay: Antigravity's attachments are local files that cannot be
  redistributed.
- Native Safari, Firefox on macOS arm64, and Windows arm64.
- Linux-host RSS and production TLS latency.

### Not included

No formal Release, no publication to a public package registry and no
production cutover. Those require explicit approval.
