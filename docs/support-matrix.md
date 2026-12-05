# Provider & Protocol Support Matrix

Generated from `registry/registry.json` and `conformance/evidence/support-matrix.json`.

## Summary

- Total providers in registry: **327**
- `full_support`: **0**
- `live_verified`: **0**
- `replay_verified` (real provider response payloads replayed offline): **1**
- `session_replay_verified` (harness-normalized session records replayed offline): **1**
- `mock_tested`: **7**
- `compatible` (declarative OpenAI-compatible, awaiting mock/live verification): **9**
- `discovered` (catalog metadata only, zero inferred protocol claims): **309**

## Verified Providers

| Provider | Status | Protocol | Tier | Evidence |
| --- | --- | --- | --- | --- |
| `amazon-bedrock` | `mock_tested` | `aws_bedrock` | `mock_tested` | `core/tests/agent_scenarios.rs` (2026-11-25), `core/tests/stream_incremental.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25), `sdk/typescript/tests/agent_conformance.test.ts` (2026-11-25) |
| `anthropic` | `replay_verified` | `anthropic_messages` | `replay_verified` | `core/tests/native_protocols.rs` (2026-11-25), `core/tests/unified_lmp.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25), `sdk/typescript/tests/agent_conformance.test.ts` (2026-11-25), `conformance/replay/validate.py` (2026-12-05), `core/tests/replay.rs` (2026-12-05), `sdk/go/unified/replay_test.go` (2026-12-05), `sdk/typescript/tests/replay.test.ts` (2026-12-05), `sdk/python/tests/test_replay.py` (2026-12-05), `conformance/replay/bindings/run.py` (2026-12-05) |
| `azure` | `mock_tested` | `azure_openai` | `mock_tested` | `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25) |
| `cohere` | `mock_tested` | `cohere` | `mock_tested` | `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25), `sdk/typescript/tests/agent_conformance.test.ts` (2026-11-25) |
| `deepseek` | `mock_tested` | `openai_chat_completions` | `mock_tested` | `core/tests/native_protocols.rs` (2026-11-25), `sdk/go/native/native_test.go` (2026-11-24), `conformance/agent/expectations.json` (2026-11-25) |
| `google` | `mock_tested` | `google_gemini` | `mock_tested` | `core/tests/native_protocols.rs` (2026-11-25), `core/tests/unified_lmp.rs` (2026-11-25), `conformance/agent/gemini-tool-loop.json` (2026-11-24), `conformance/agent/expectations.json` (2026-11-25), `sdk/typescript/tests/browser_check.mjs` (2026-11-25) |
| `google-vertex` | `mock_tested` | `google_vertex_ai` | `mock_tested` | `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25) |
| `ollama` | `mock_tested` | `ollama` | `mock_tested` | `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25) |
| `openai` | `session_replay_verified` | `openai_responses` | `session_replay_verified` | `core/tests/native_protocols.rs` (2026-11-25), `core/tests/unified_lmp.rs` (2026-11-25), `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25), `sdk/typescript/tests/agent_conformance.test.ts` (2026-11-25), `gateway/gateway_test.go` (2026-11-24), `conformance/replay/validate.py` (2026-12-05), `core/tests/replay.rs` (2026-12-05), `sdk/go/unified/replay_test.go` (2026-12-05), `sdk/typescript/tests/replay.test.ts` (2026-12-05), `sdk/python/tests/test_replay.py` (2026-12-05), `conformance/replay/bindings/run.py` (2026-12-05) |
| `openai` | `session_replay_verified` | `openai_chat_completions` | `mock_tested` | `core/tests/native_protocols.rs` (2026-11-25), `core/tests/unified_lmp.rs` (2026-11-25), `core/tests/agent_scenarios.rs` (2026-11-25), `conformance/agent/expectations.json` (2026-11-25), `sdk/go/unified/agent_conformance_test.go` (2026-11-25), `sdk/typescript/tests/agent_conformance.test.ts` (2026-11-25), `gateway/gateway_test.go` (2026-11-24), `conformance/replay/validate.py` (2026-12-05), `core/tests/replay.rs` (2026-12-05), `sdk/go/unified/replay_test.go` (2026-12-05), `sdk/typescript/tests/replay.test.ts` (2026-12-05), `sdk/python/tests/test_replay.py` (2026-12-05), `conformance/replay/bindings/run.py` (2026-12-05) |

## Offline Replay Evidence

| Provider | Protocol | Tier | Corpus | Evidence class | Completeness | Collected | Hash |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `anthropic` | `anthropic_messages` | `replay_verified` | `anthropic-claude-code-wire` | `wire_replay` | request=reconstructed, response=exact, stream=absent | 2026-11-06T06:18:30.878Z | `4cb31138adf7` |
| `openai` | `openai_responses` | `session_replay_verified` | `openai-codex-session` | `session_replay` | request=reconstructed, response=normalized, stream=absent | 2026-12-05T02:52:39Z | `4b8384e731e4` |

Replay tiers are per protocol. `replay_verified` requires wire_replay evidence (exact provider
response payloads); `session_replay_verified` is limited to harness-normalized records and
never claims wire fidelity. No provider is promoted by another provider's replay result.

## Declarative Compatible Providers (`compatible`)

`fireworks-ai`, `groq`, `mistral`, `moonshotai`, `openrouter`, `siliconflow`, `togetherai`, `xai`, `zhipuai`
