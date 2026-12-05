# Changelog

All notable changes to LingXiModelSDK are recorded here. The project follows
`2.0.0-alpha.N` pre-release versioning until the first stable 2.0.

## 2.0.0-alpha.1

First cross-language, cross-provider release candidate. Three independent entry
points — Model Catalog, Native Provider, Unified Provider — in ten languages,
with offline replay of real captured traffic as the primary protocol acceptance
mechanism.

### Added

- **Model Catalog** in ten languages: Swift, Rust, Go, TypeScript/JavaScript,
  Python, Java, Kotlin, C#, C++20 and Dart, all conforming to
  `specs/catalog-v2.md` and the shared fixtures in `conformance/catalog/`.
- **Provider Registry** with 327 providers, generated from curated definitions
  plus the public catalog, and never inferring protocol compatibility from an
  upstream npm package name.
- **Native Provider** for nine protocols: OpenAI Chat Completions, OpenAI
  Responses, Anthropic Messages, Google Gemini, AWS Bedrock, Google Vertex AI,
  Azure OpenAI, Ollama and Cohere — including AWS SigV4 and SSE, NDJSON and
  Amazon Event Stream framing.
- **Unified Provider** implementing LMP v1 with explicit unsupported-feature
  errors and no silent downgrade.
- **Optional HTTP Gateway** with SSRF-safe dialing, redirect blocking, bearer
  auth, a 16 MiB body cap, secret redaction and per-client rate limiting.
- **Real-world replay framework** (`conformance/replay/`): nine corpora, 50
  turns, an independent reference model, an offline replay server with four
  framings and deterministic fault injection, and one shared driver that
  replays the same corpus through all seven FFI bindings.
- **Evidence tiers** `session_replay_verified` and `replay_verified`, tracked
  per protocol, generated into the support matrix.
- **Distribution acceptance** (`scripts/verify-distribution.sh`): every
  candidate artifact is installed into an empty project and exercised through
  eight public-API checks, plus a downstream agent loop.
- **Load harness** (`scripts/agent-load.sh`) measuring throughput, latency
  percentiles, cancel latency and resource use at 1 / 8 / 32 / 128 concurrency,
  with a raw HTTP baseline so SDK overhead is a difference rather than an
  assumption.
- **Release metadata gate** (`scripts/verify-release-metadata.py`): version
  consistency across every manifest, licence declarations, artifact SHA-256 and
  a CycloneDX SBOM.

### Fixed

Defects found by the Phase 9/10 audits and replay work. Each has a permanent
regression test.

- A stream whose body ended without the protocol's terminal frame was normalized
  into a clean `message_end`, so a truncated answer looked finished. It now ends
  with a terminal `truncated_stream` error, in Rust, Go, TypeScript and the
  independent reference.
- Gemini recorded `finishReason` but never marked the stream terminal, so Gemini
  truncation was undetectable.
- Bedrock emits `messageStop` before the `metadata` usage frame; the streaming
  reader stopped at the terminal event and dropped the token totals.
- An explicitly reported all-zero usage matched the default and was suppressed,
  erasing the difference between "the provider reported zero" and "no usage
  frame".
- Chat Completions reported `total_tokens` as 0 when the provider omitted it,
  reading as a measured zero.
- The Gateway rate limiter's per-client table grew for the lifetime of the
  process, making rate limiting a memory-exhaustion path.
- The Swift binding exposed no stream-normalization entry point at all.
- The OpenCode importer wrote unredacted raw session records into a committed
  corpus; the corpus validator now refuses absolute paths, credentials, emails
  and auth headers, and refuses an over-claimed `unicode_multibyte` capability.

### Known limitations

See [docs/known-limitations.md](docs/known-limitations.md).

### Not included

No formal Release, no publication to a public package registry and no
production cutover. Those require separate approval.