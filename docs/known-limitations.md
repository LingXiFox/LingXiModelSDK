# Known limitations

Everything here is true of `2.0.0-alpha.1` as built and verified on
2026-12-05. Nothing in this file is aspirational.

## Distribution

- **The published packages do not bundle the Rust core.** Every language that
  binds to it must build or obtain `liblingxi_core` and point
  `LINGXI_CORE_LIB` at it. This is the alpha's main install gap.
- **Kotlin has no build manifest.** Its version lives in `sdk/kotlin/VERSION`
  and the JAR is produced by `kotlinc`; there is no Gradle or Maven build.
- **The C++ SDK ships no HTTP client.** A host application must inject a
  transport; the consumer in `conformance/consumer/cpp` shows the seam.
- **The C# package is a prerelease**, so `dotnet add package` needs
  `--prerelease`.
- The C++ package is header-only; consumers link `liblingxi_core` themselves.

## Evidence

- **No provider has credentialed live verification.** `live_verified` is 0.
- **No raw HTTP or SSE bytes were ever captured.** No harness on the source host
  retained headers or raw frames, so transport framing is exercised against
  spec-derived frames and is never claimed as captured traffic.
- **Only two providers carry replay evidence**: `anthropic` /
  `anthropic_messages` is `replay_verified` (real provider response objects),
  and `openai` / `openai_responses` is `session_replay_verified` (harness
  records). `openai_chat_completions` stays `mock_tested`, and no other
  OpenAI-compatible provider was promoted.
- **Gemini, Vertex, Bedrock, Azure OpenAI, Ollama and Cohere have no real
  corpus.** The Antigravity CLI's trajectory database stores protobuf step blobs
  with no descriptors in the app bundle; its JSON transcripts provided the
  Gemini corpus, but no equivalent exists for the others.
- **Codex `custom_tool_call` is not mapped** by the Responses adapter, so those
  items are excluded from the corpus and the gap is recorded rather than
  reshaped.
- **Cache-write counters are unasserted** where the provider envelope has no
  field for them, instead of being reported as a measured zero.
- **Multimodal replay is uncovered.** Antigravity's attachments are local files
  that cannot be redistributed, and no other harness stored images.
- **No corpus contains a text-only final turn after a tool roundtrip**, so the
  downstream agent loop asserts the two shapes against two upstreams.

## Platforms and browsers

- **Native Safari is unverified.** Playwright's WebKit passed 17 checks, which
  is recorded separately from a Safari run.
- **Firefox could not run on the macOS arm64 build host.** Playwright's Firefox
  bundle is ad-hoc signed and Gatekeeper rejects it; Firefox is covered by the
  Linux CI matrix instead.
- **Linux x86_64, Linux arm64 and Windows x86_64 are covered by CI**, not by the
  macOS build host.
- Windows arm64 is untested.

## Performance

- The load harness's absolute throughput and latency are bounded by the Python
  mock upstream from 8 concurrency upward; the SDK overhead figure (the
  difference against a raw HTTP baseline) is the meaningful number.
- Idle-pool decay, production TLS latency, Linux-host RSS and target-host
  startup are unmeasured.
- The soak and load runs were executed on macOS arm64 only.

## Protocol and API surface

- Structured output is explicitly unsupported on Anthropic Messages, and
  `image_url` blocks are unsupported on Gemini and Vertex; both return typed
  errors rather than downgrading.
- Server-side conversation state (`store` / `previous_response_id`) is not
  implemented.
- Vertex embeddings are explicitly unsupported.
- No streaming backpressure beyond transport-level flow control: a consumer
  that stops reading relies on the connection close path.