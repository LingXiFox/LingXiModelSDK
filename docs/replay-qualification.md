# Real-world Session Replay & Release Qualification

Offline replay of real agent-harness traffic is the primary protocol acceptance
mechanism for `2.0.0-alpha.1`. Credentialed live verification remains an
optional supplement; nothing in this document depends on an API key, network
access or quota.

Everything here is enforced by tests: `conformance/replay/validate.py`,
`core/tests/replay.rs`, the Go/TypeScript/Python replay suites and
`conformance/replay/bindings/run.py`.

## 1. Evidence classes

Three classes are kept strictly separate. A corpus may only claim what its
data actually contains, and `conformance/replay/validate.py` refuses
combinations that would overstate the evidence.

| Class | What it proves | Allowed completeness |
| --- | --- | --- |
| `wire_replay` | The provider's own response object was captured | `response` must be `exact` |
| `session_replay` | A harness recorded its normalized view of the exchange | `response` must be `normalized` or `absent`, `source.kind` must be `harness_session_store` |
| `synthetic_mock` | Frames or payloads were authored from a spec | no wire claim |

A session record is **never** re-serialized into provider JSON and then
presented as real wire traffic. Where a provider-shaped payload is rebuilt so a
Native Provider can be driven, the corpus says so in `completeness.notes`.

## 2. Corpora

| Corpus | Protocol | Class | Turns | Source | Completeness |
| --- | --- | --- | --- | --- | --- |
| `anthropic-claude-code-wire` | `anthropic_messages` | `wire_replay` | 5 | Claude Code 2.1.317 session capture | request reconstructed, response exact, stream absent |
| `anthropic-claude-code-wire-stream` | `anthropic_messages` | `synthetic_mock` | 5 | spec-derived frames over the recorded responses | stream reconstructed |
| `openai-codex-session` | `openai_responses` | `session_replay` | 5 | Codex 0.166.0-alpha.6 rollout log | request reconstructed, response normalized, stream absent |
| `openai-codex-session-stream` | `openai_responses` | `synthetic_mock` | 5 | spec-derived frames | stream reconstructed |
| `openai-opencode-session` | `openai_responses` | `session_replay` | 9 | OpenCode session store | request reconstructed, response normalized, stream absent |
| `openai-opencode-session-stream` | `openai_responses` | `synthetic_mock` | 9 | spec-derived frames | stream reconstructed |

38 turns in total. `conformance/replay/index.json` records the evidence class,
provenance, completeness, capabilities, content hash and byte count of each
corpus, and `validate.py` recomputes the hashes.

The committed corpus plus its index hash is the artifact of record. Re-running
an importer against a live harness store can select a different window and
produce a different corpus; whenever that happens the hash in
`registry/curated/*.json` must be re-synced, and `registry/scripts/test_registry.py`
fails until it is.

### What the corpora cover

- multi-turn histories with tool results fed back across turns
- parallel tool calls in one assistant turn
- reasoning blocks, including opaque state (Anthropic thinking signatures,
  OpenAI `encrypted_content`) that must survive a roundtrip
- prompt-cache accounting and usage totals
- long context (tens of thousands of cached input tokens)

Redaction replaces free text with same-length ASCII filler, so no corpus claims
`unicode_multibyte`; `validate.py` fails a corpus that claims it without
non-ASCII content. UTF-8 boundary coverage therefore comes from the explicit
chunk-boundary test in `core/tests/replay.rs` and the replay server's
`--truncate-mid-byte` fault, both of which use clearly synthetic payloads.

### What they do not cover

- **Raw HTTP framing.** No harness on the source host retained headers or raw
  bytes, and no SSE capture exists anywhere. Transport framing is therefore
  exercised by the replay server against spec-derived frames, never claimed as
  captured traffic.
- **Gemini, Vertex, Bedrock, Azure, Ollama and Cohere replay.** The Antigravity
  CLI stores raw protobuf step payloads that could not be decoded into Gemini
  wire records, so no real corpus exists for them. They stay at `mock_tested`
  and must not be promoted on the strength of another provider's replay.
- **`custom_tool_call`.** Codex leans on freeform tool calls that the Responses
  adapter does not map; those items are dropped and the gap is recorded in the
  corpus notes rather than reshaped into `function_call`.
- **Cache-write counters.** The Responses envelope has no field for them, so
  they are left unasserted instead of being reported as a measured zero.
- **Endpoints.** Session records do not record which base URL served them. The
  evidence covers protocol shape, not a specific deployment.

## 3. How expectations are produced

`conformance/replay/importers/reference.py` is an independent model of LMP
request translation, response normalization and stream reassembly, transcribed
from `specs/lmp-v1.md` and the provider wire protocols. It shares no code with
`core/src/lmp/adapters.rs` or any SDK, so an expectation can never come from the
implementation under test.

Each importer cross-checks its rebuilt payload against that reference and
aborts on disagreement. This caught real defects during construction: a dropped
reasoning summary, a cache-write counter reported as `0` where the provider
reported nothing, and an orphan tool result left behind by a dropped tool call.

The reference stream model was itself validated against the pre-existing
`conformance/agent/expectations.json`, which caught two bugs in it (a path
walker that could not index arrays, and Bedrock frames dispatched on a key that
had already been unwrapped).

## 4. Replay framework

`conformance/replay/server/replay_server.py` serves a corpus over loopback HTTP
with no credentials:

- non-streaming JSON, SSE, NDJSON and Amazon Event Stream framing
- multi-turn request matching; the server records a per-turn subset comparison
  of the request it received against the recorded provider request
- original event order, with delta segmentation deliberately splitting JSON
  tokens, words and multi-byte characters
- deterministic fault injection: fixed or seeded-random chunk sizes, per-chunk
  delay, abrupt disconnect (no terminating chunk), and truncation inside a
  multi-byte UTF-8 sequence

`core/tests/replay.rs` drives the shipping core through all of it: translation,
normalization and stream reassembly against the recorded expectations, a
non-streaming round trip that asserts the server saw a matching request, a
chunked SSE round trip that must fold back into the recorded message, a dropped
upstream that must surface as an error, and a chunk-boundary test that splits
multi-byte characters.

## 5. Language coverage

All ten SDKs replay the same corpus.

| Language | Suite |
| --- | --- |
| Rust | `core/tests/replay.rs` (includes the HTTP replay server) |
| Go | `sdk/go/unified/replay_test.go` |
| TypeScript | `sdk/typescript/tests/replay.test.ts` |
| Python | `sdk/python/tests/test_replay.py` |
| Java, Kotlin, Swift, C++, C#, Dart | `conformance/replay/bindings/run.py` with one thin dumper per language |

The seven FFI bindings share one driver so the assertions live in a single
place; each dumper only marshals jobs into its own bridge and prints results.
That keeps binding consistency honest: a marshalling bug in any language fails
the same comparison the native suites use.

Adding `normalizeStreamEvents` to the Swift binding was required for this: the
Swift `RustCore` exposed translation and response normalization but had no
stream-normalization entry point at all.

## 6. Evidence tiers

`registry/registry.json` gained two tiers between `mock_tested` and
`live_verified`:

- `replay_verified` — wire-replay evidence (exact provider response payloads)
- `session_replay_verified` — harness-normalized session records

Tiers are tracked **per protocol**. A provider's `verificationStatus` is the
highest tier any of its protocols reached, and `scripts/generate-support-report.py`
fails if a provider's status is not its highest protocol tier, if a protocol's
tier disagrees with the evidence matrix, if a replay corpus hash does not match
`conformance/replay/index.json`, or if a tier is claimed without the matching
evidence class.

Current state:

| Provider | Protocol | Tier | Corpus |
| --- | --- | --- | --- |
| `anthropic` | `anthropic_messages` | `replay_verified` | `anthropic-claude-code-wire` |
| `openai` | `openai_responses` | `session_replay_verified` | `openai-codex-session` |
| `openai` | `openai_chat_completions` | `mock_tested` | — |

No other provider was promoted. The OpenCode corpus was recorded against a
relay (`nyro`) that is not in the registry, so it contributes protocol coverage
without promoting any registry entry.

## 7. Privacy

Raw session data is read locally and never leaves the machine. Importers strip
credentials, authorization headers, cookies, account identifiers, file paths and
free text; free text becomes same-length neutral filler so block counts, order
and length survive, opaque signatures become deterministic length- and
alphabet-preserving placeholders, and cross-turn identifiers are mapped through
one stable table. Raw harness directories are git-ignored; only inspected,
redacted corpora are committed.

The consequence is stated in the corpora themselves: thinking signatures are
asserted as shape and roundtrip only, never as wire authenticity.