# Phase 10 — Release Candidate Hardening & Final Acceptance

Persistent task ledger for Phase 10. **Re-read this file first after any context
compression or session resume.** Status values: `TODO`, `WIP`, `DONE`,
`BLOCKED` (external, with evidence), `N/A`.

Target: `2.0.0-alpha.1` release-candidate quality on branch `rewrite/2.0`.
Frozen by policy: core architecture, tech stack, protocol design. No
refactors without measurable benefit; no new languages, protocols or features
for their own sake.

Base commit: `a16f46d` (Phase 9).

## P0 — Full engineering audit

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P0.1 | Persistent task ledger in-repo | DONE | this file | — |
| P0.2 | Audit for stubs, placeholder logic, fake success returns, silent downgrade, swallowed errors | DONE | repo-wide sweeps for TODO/FIXME/unimplemented/placeholder/stub/empty-catch/hardcoded-ok found none; unwrap audit of `core/src`, `sdk/rust/src`, `gateway` found only infallible cases (String write, constant CString, bounds-proven Event Stream reads) | — |
| P0.3 | Public API completeness for all ten SDKs | DONE | Swift `RustCore` gained `normalizeStreamEvents`; the distribution consumers exercise catalog, registry, native, unified, stream, tool call, error and cancel through published entry points in all ten languages | pending |
| P0.4 | Semantic divergence Rust / Go / TypeScript | DONE | completion semantics unified and asserted by mirrored suites in `core/tests/stream_completion.rs`, `sdk/go/unified/stream_completion_test.go` and `sdk/typescript/tests/stream_completion.test.ts` | pending |
| P0.5 | FFI memory ownership, resource release, thread safety, concurrency, cancel races | DONE | handles are monotonic ids resolved through a registry, never dereferenced; `core/tests/robustness.rs` covers forged, stale and NULL handles, double close, close-while-blocked and concurrent streams; `u32_at` bounds are proven by the frame-size validation | pending |
| P0.6 | Native Provider preserves upstream-required information | DONE | the Native path returns the provider's own JSON untouched (asserted by every consumer's `native` check), LMP responses keep a `raw` field, and `unknown_events_and_extension_fields_are_tolerated` proves unknown fields survive | pending |
| P0.7 | Unified Provider strictly follows LMP spec | DONE | the independent reference is transcribed from `specs/lmp-v1.md` and cross-checks every corpus turn; unsupported capabilities return typed errors and are asserted by the agent conformance suite | pending |
| P0.8 | Tests exercise public APIs, not only internal helpers | DONE | the distribution consumers and `core/tests/replay.rs` drive published entry points; internal helpers are covered separately by unit tests | pending |
| P0.9 | Docs / support matrix / implementation agreement | DONE | `scripts/generate-support-report.py --check` fails on any drift, `scripts/verify-release-metadata.py` gates versions and licences, and `docs/known-limitations.md` states every gap | pending |

### Defects found and fixed (audit log)

| Defect | Severity | Fix | Regression test |
| --- | --- | --- | --- |
| A body that ended without a protocol terminal frame was normalized into a clean `message_end`, so a truncated stream looked like a completed answer | release-blocking | `StreamNormalizer` tracks a terminal frame and emits a terminal `truncated_stream` error otherwise (Rust, Go, TypeScript, and the independent reference) | `core/tests/stream_completion.rs`, `sdk/go/unified/stream_completion_test.go`, `sdk/typescript/tests/stream_completion.test.ts` |
| Gemini recorded `finishReason` but never marked the stream terminal, so Gemini truncation was undetectable | release-blocking | `terminal_seen` set on `finishReason` in all three implementations | same suites |
| Bedrock emits `messageStop` before the `metadata` usage frame, and the streaming reader stopped at the terminal event, dropping usage | release-blocking | `expects_trailing_frames()` keeps the reader going for Bedrock; the incremental normalizer reports `done` accordingly | same suites |
| An explicitly reported all-zero usage matched the default and was suppressed, erasing "reported zero" vs "absent" | correctness | `emit_usage` emits the first usage frame unconditionally | same suites |
| Chat Completions reported `total_tokens` 0 when the provider omitted it, reading as a measured zero | correctness | fallback to input + output, matching every other protocol | same suites |

## P1 — Expand real replay corpora

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P1.1 | OpenAI Chat Completions corpus (incl. DeepSeek-compatible real usage) | DONE | `openai-chat-relay-session`: 2 turns from a billion-context relay session, real tool-call ids, `reasoning_content`, 81,673 prompt tokens | pending |
| P1.2 | Gemini corpus: investigate Antigravity CLI protobuf, descriptors, decoders, other log sources | DONE | protobuf step DBs are undecodable (no descriptors in the app bundle); the CLI's `brain/*/logs/transcript.jsonl` is plain JSON and yielded `gemini-antigravity-session` (5 turns, thinking, parallel tool calls, 300k-token cache reads) plus a spec-derived stream variant | pending |
| P1.3 | Ollama / other local inference corpus | BLOCKED | no Ollama binary, no local inference service and no `11434` listener on this host; no other local inference logs found | — |
| P1.4 | Vertex / Bedrock / Azure OpenAI / Cohere corpora | BLOCKED | no harness on this host speaks these protocols; the only Vertex/Azure/Cohere-shaped JSON on disk is this repository's own mock fixtures, which must not be mistaken for traffic | — |
| P1.5 | Complex scenarios: long context, parallel tools, reasoning/signature roundtrip, cache, multimodal, structured output, Codex `custom_tool_call`, upstream errors/rate limits/abnormal termination | DONE with gaps | covered: long context (300k-token cache reads), parallel tool calls, reasoning and signature roundtrip, prompt-cache and usage totals, and 41 real upstream errors in `conformance/replay/evidence/upstream-errors.json` asserted by `core/tests/error_classification.rs`. **Not covered, with reasons**: multimodal (Antigravity attachments are local files that cannot be redistributed), structured output (no recorded session used it), Codex `custom_tool_call` (the Responses adapter does not map it, so those items are excluded rather than reshaped) | pending |
| P1.6 | Split evidence grades: raw response-object replay vs full HTTP byte-stream replay | DONE | `evidenceClass` separates `wire_replay` (exact provider response objects) from `session_replay`; `completeness.stream` separates `exact` from `reconstructed`; no corpus claims a byte stream | pending |
| P1.7 | Redaction, privacy scan, provenance and integrity for every new corpus | DONE | `validate.py` scans every corpus file for absolute paths, credentials, emails and auth headers, and fails an over-claimed `unicode_multibyte` | pending |

## P2 — Protocol correctness and runtime robustness

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P2.1 | Arbitrary byte fragmentation: SSE, NDJSON, Amazon Event Stream | DONE | `core/tests/robustness.rs` drives 1-3 byte NDJSON chunks and 5-byte Event Stream chunks; `core/tests/replay.rs` drives seeded SSE chunks | pending |
| P2.2 | UTF-8 multi-byte across fragments | DONE | `sse_parser_reassembles_utf8_split_across_chunks` plus the replay server's `--truncate-mid-byte` | pending |
| P2.3 | Streamed tool-argument assembly and tool-call id correspondence | DONE | `streamed_tool_arguments_assemble_with_their_call_id` in all three implementations | pending |
| P2.4 | Multi-turn reasoning / signature / opaque-state roundtrip | DONE | `anthropic_signature_survives_after_thinking_text`, the replay corpora's `opaque_state_roundtrip` capability, and the Antigravity/Codex encrypted-reasoning corpora | pending |
| P2.5 | Missing vs null vs zero vs empty-string semantics | DONE | `null_zero_and_absent_stay_distinct`; the explicit-zero usage defect it found is fixed | pending |
| P2.6 | Unknown event types, new fields, provider extension fields | DONE | `unknown_events_and_extension_fields_are_tolerated` | pending |
| P2.7 | Timeout, active cancel, connection reset, abnormal EOF | DONE | `stream_incremental.rs` covers idle timeout, cancel and truncated bodies; `robustness.rs` covers close-while-blocked | pending |
| P2.8 | Concurrency, streaming backpressure, slow consumer | DONE | `a_slow_consumer_still_receives_every_event_in_order` (40 frames, 1 ms between reads) and `concurrent_streams_stay_independent` | pending |
| P2.9 | FFI handle double-free, invalid handle, cancel/free race | DONE | `forged_and_stale_handles_are_rejected_without_dereferencing`, `close_while_a_read_is_blocked_is_safe`, and the existing idempotent-close coverage | pending |
| P2.10 | HTTP 400/401/403/429/500/502/503 classification | DONE | `core/tests/error_classification.rs`, grounded in the 41 real upstream errors | pending |
| P2.11 | No protocol may treat a truncated stream as a clean completion | DONE | `every_protocol_reports_a_truncated_stream` for all nine protocols | pending |
| P2.12 | Equivalent results across Rust / Go / TS / bindings; independent reference stays independent | DONE | mirrored suites in Rust, Go and TypeScript; seven bindings through one shared driver; the reference shares no code with the implementations | pending |

## P3 — Cross-platform and browser acceptance

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P3.1 | macOS arm64 | DONE | full local suite, soak, agent load, browsers | — |
| P3.2 | Linux x86_64 | DONE | six existing workflows plus `replay.yml` on `ubuntu-latest` | — |
| P3.3 | Linux arm64 | DONE | `cross-platform.yml` `ubuntu-24.04-arm` job | pending |
| P3.4 | Windows x86_64 | DONE | `cross-platform.yml` `windows-latest` job, including `lingxi_core.dll` loading | pending |
| P3.5 | Node.js runtime | DONE | Node 24 in CI, Node 26 locally | — |
| P3.6 | Chromium browser run of built SDK (Catalog + Native + Unified public APIs) | DONE | 17 checks in Playwright Chromium 159.0.8154.6; 16 checks in system Chrome | pending |
| P3.7 | Firefox browser run | BLOCKED locally, CI covers | Playwright's macOS arm64 Firefox is ad-hoc signed and Gatekeeper rejects it (`spctl`: "code has no resources but signature indicates they must be present"); every launch fails with "Could not find profile folder" | pending |
| P3.8 | WebKit browser run (recorded separately from native Safari) | DONE | 17 checks in Playwright WebKit 27.2; native Safari remains unverified | pending |
| P3.9 | Dynamic library loading, arch detection, error messages, install paths, dependency declarations outside the dev repo | DONE | every distribution consumer runs from a temp project and loads the core through `LINGXI_CORE_LIB`; `cross-platform.yml` additionally asserts an out-of-repo absolute-path load with the LMP C ABI symbols on Linux arm64 and Windows | pending |

## P4 — Performance and security acceptance

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P4.1 | Long soak re-run | DONE | `./scripts/soak.sh 1800` on 2026-12-05: 821 rounds, 7,389 completions / streams / cancels, 821 embeddings and reranks, 0 failures, RSS 7,712 KiB to 7,872 KiB, descriptors 8 to 8, recorded in the performance audit | pending |
| P4.2 | Agent-shaped load at 1 / 8 / 32 / 128 concurrency | DONE | `scripts/agent-load.sh`, 20 s per level, 0 failures at every level | pending |
| P4.3 | Throughput, SDK latency, first-event latency, P50/P95/P99, CPU, memory, fds, connections, cancel latency, long-run growth, connection reuse | DONE | `docs/agent-load.json` plus the audit table; long-run growth still comes from the soak | pending |
| P4.4 | Separate SDK overhead from mock-upstream overhead | DONE | the driver measures a raw HTTP baseline for the same payload and the upstream reports its own service time; overhead is reported as a difference | pending |
| P4.5 | Gateway SSRF, redirects, auth, request size limits, rate limiting, log redaction, resource exhaustion | DONE | SSRF dial validation, redirect blocking, egress allowlist, constant-time bearer auth, 16 MiB body cap and secret redaction were reviewed and are covered by `gateway/gateway_test.go`. **Defect found and fixed**: the rate limiter's per-client table grew for the process lifetime, so rotating source addresses was a memory-exhaustion path; it now sweeps idle keys and caps the table | pending |
| P4.6 | Any optimisation backed by a reproducible benchmark | DONE | no optimisation was made in Phase 10; the harness exists to police future ones | pending |

## P5 — Real distribution acceptance for ten SDKs

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P5.1 | Build candidate artifacts for all ten languages | DONE | `scripts/verify-distribution.sh` builds the npm tarball, wheel, Go module, Rust crates, Swift package, Java and Kotlin JARs, NuGet package, Dart path package and CMake consumer | pending |
| P5.2 | Install, import and run in an empty project: catalog load, provider query, native request, unified request, streaming, tool calls, errors, cancel | DONE | eight checks per language in `conformance/consumer`; all ten languages pass | pending |
| P5.3 | Rust-core-dependent languages obtain, locate and load the platform library by documented means | DONE | **Finding**: the published packages do not bundle the core; a consumer must build or obtain `liblingxi_core` and set `LINGXI_CORE_LIB`. Documented in `conformance/consumer/README.md`, and the cross-platform workflow asserts an out-of-repo absolute-path load | pending |
| P5.4 | Platform support matrix, minimum language versions, runtime deps, install methods | DONE | language and platform table in `docs/platform-acceptance.md`, including minimum versions, runtime dependencies, install route and where each artifact was verified | pending |
| P5.5 | Release build flow, version consistency, SHA-256 checksums, licence check, SBOM | DONE | `scripts/verify-release-metadata.py` gates every manifest's version, the licence declarations, artifact SHA-256 and a CycloneDX SBOM; it found that Kotlin declared no version, now `sdk/kotlin/VERSION` | pending |

## P6 — Real downstream usage acceptance

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P6.1 | Standalone minimal agent consumer project using candidate artifacts | DONE | `conformance/consumer/typescript/agent.mjs`, installed from the packed tarball into an empty project | pending |
| P6.2 | Full multi-turn agent loop against replay upstream, no API key | DONE | each turn is built from the stream, tools are executed for real and their results fed back; no API key anywhere | pending |
| P6.3 | Public SDK API only; no internal modules, no hardcoded responses | DONE | only `@lingxifox/model-sdk` and `@lingxifox/model-sdk/unified` are imported; the loop's next step is decided by whatever the upstream returns | pending |

**P6 note.** No recorded session on this host contains both a tool roundtrip
and a text-only final turn, so the two shapes are asserted separately against
two upstreams: `agent-tools` against the Claude Code corpus (multi-turn tool
calls, results fed back, follow-up requests) and `agent-final` against the Codex
corpus (the model answers with text and the loop stops). Both are part of
`scripts/verify-distribution.sh`.

## P7 — Release candidate wrap-up

| # | Task | Status | Evidence | Commit |
| --- | --- | --- | --- | --- |
| P7.1 | Version unification `2.0.0-alpha.1` across all packages | DONE | `scripts/verify-release-metadata.py` enforces it; Python's PEP 440 `2.0.0a1` is accepted as the same release | pending |
| P7.2 | README, Quick Start, per-language examples, API docs | DONE | README quick start for the three entry points and the core-library install route; per-language usage lives in each SDK README and the consumer programs | pending |
| P7.3 | Support matrix, perf/security audit, known limits, CHANGELOG | DONE | `docs/support-matrix.md` (generated), `docs/performance-security-audit.md`, `docs/known-limitations.md`, `CHANGELOG.md` | pending |
| P7.4 | Swift 1.x → 2.0 migration guide | DONE | `docs/migration-swift-1-to-2.md`, including the prerelease resolution caveat | pending |
| P7.5 | Release and deployment notes | DONE | `docs/release-2.0.0-alpha.1.md` and `docs/publishing.md` | pending |
| P7.6 | ROADMAP items marked completed or superseded | DONE | Phase 10 section records what it supersedes from Phase 8 | pending |
| P7.7 | Verified vs experimental capability labelling | DONE | evidence tiers in the support matrix, `docs/known-limitations.md`, and the platform table's "verified" column | pending |

## Hard completion conditions

1. Every P0–P7 task is `DONE`, or `BLOCKED` with verifiable external evidence.
2. All release-blocking defects found are fixed.
3. All ten SDKs pass a full regression run.
4. Every necessary CI workflow ran on the final release-candidate commit and passed.
5. CI commit SHAs verified — a green run on an older commit is not acceptance.
6. No test deleted, assertion weakened, error ignored or failing job made optional to obtain green CI.
7. Candidate artifacts built and installed-and-run in an independent consumer project.
8. Final commit pushed; working tree has no missing Phase 10 changes.
9. All known limits and unverified capabilities recorded truthfully.

## Out of scope without explicit approval

Merging `main`, creating a formal Release, publishing to public package
registries, production cutover.