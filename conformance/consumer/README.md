# Distribution consumer checks

Every candidate artifact is installed into an empty project outside the
repository and exercised through the SDK's **public** API. A build that merely
compiles does not count, and no check may call an internal module or hardcode a
response.

The runner is `scripts/verify-distribution.sh`. It starts the Phase 9 replay
server on `conformance/replay/corpora/anthropic-claude-code-wire-stream`, so
every consumer runs offline with no API key.

## The eight checks

Each consumer prints one `PASS <check>` or `FAIL <check>: <detail>` line per
check, and the runner fails if any line is missing or failing.

| Check | What it proves |
| --- | --- |
| `catalog` | The published catalog entry point decodes the v2 fixture and finds a model by qualified id. |
| `registry` | The provider registry loads and resolves an endpoint for a provider and protocol. |
| `native` | The Native Provider sends a provider-native payload to the replay upstream and gets a recorded response. |
| `unified` | The Unified Provider completes an LMP request and returns normalized content. |
| `stream` | The Unified Provider streams incrementally and the terminal event is a clean `message_end`. |
| `tool_call` | A normalized tool call keeps its id, name and arguments. |
| `error` | An upstream failure surfaces as an error instead of an empty success. |
| `cancel` | A stream can be cancelled and the handle terminates. |

## Inputs the runner provides

| Variable | Meaning |
| --- | --- |
| `LINGXI_CONSUMER_UPSTREAM` | Replay server base URL |
| `LINGXI_CONSUMER_CATALOG` | Path to `conformance/catalog/fixtures/v2_catalog.json` |
| `LINGXI_CONSUMER_REGISTRY` | Path to `registry/registry.json` |
| `LINGXI_CORE_LIB` | Absolute path to the built core shared library |

The catalog and registry paths are test data, not SDK dependencies. The core
library path is the documented install route for the languages that bind to the
Rust core: the published packages do not bundle it, so a consumer must build or
obtain `liblingxi_core` and point `LINGXI_CORE_LIB` at it. That limitation is
recorded in [publishing.md](../../docs/publishing.md).

## Per-language consumer

| Language | Consumer | Artifact |
| --- | --- | --- |
| TypeScript | `typescript/consumer.mjs` | `npm pack` tarball |
| Python | `python/consumer.py` | wheel |
| Go | `go/main.go` | module (replace directive) |
| Rust | `rust/src/main.rs` | `cargo package` crate |
| Swift | `swift/Sources/Consumer/main.swift` | path package |
| Java | `java/Consumer.java` | JAR |
| Kotlin | `kotlin/Consumer.kt` | JAR |
| C# | `csharp/Program.cs` | `dotnet pack` nupkg |
| Dart | `dart/bin/consumer.dart` | path dependency |
| C++ | `cpp/consumer.cpp` | CMake install |