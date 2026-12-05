# Platform and Browser Acceptance

What was actually executed, on which host, and what remains covered only by CI.
Nothing here is inferred from a green run on a different commit or host.

## Language and platform support

Minimum versions and runtime requirements come from the manifests; the
"verified" column says where the artifact was actually installed and run (see
[the consumer checks](../conformance/consumer/README.md)).

| Language | Minimum | Runtime dependency | Install route | Verified |
| --- | --- | --- | --- | --- |
| Swift | Swift 6 tools, macOS 13 | `liblingxi_core` | Swift Package Manager (path or git tag) | macOS arm64 |
| Rust | edition 2021 | none for `lingxi-model-sdk`; `lingxi-core` needs reqwest/serde/tokio | `cargo` | macOS arm64 |
| Go | 1.23 | none | module proxy or git tag | macOS arm64; Linux arm64 in CI |
| TypeScript / JavaScript | Node 20 | none at runtime; the Native/Unified paths need `liblingxi_core` | npm | macOS arm64, Node 24 and 26; Chromium and WebKit |
| Python | 3.10 | `liblingxi_core` through ctypes | wheel | macOS arm64 |
| Java | JDK 22 (FFM) | `liblingxi_core` | JAR / Maven | macOS arm64 |
| Kotlin | JVM target 22 | `liblingxi_core` | JAR | macOS arm64 |
| C# | .NET 8 | `lingxi_core` through P/Invoke | NuGet (prerelease) | macOS arm64; Windows x86_64 in CI |
| C++20 | C++20 compiler | `liblingxi_core`; the SDK ships no HTTP client, so the host injects a transport | CMake package | macOS arm64 |
| Dart | 3.0 | `liblingxi_core` through dart:ffi | pub | macOS arm64 |

**The published packages do not bundle the Rust core.** Every language that
binds to it must build or obtain `liblingxi_core` and point `LINGXI_CORE_LIB`
at it (or place it where the binding's search order finds it). That is the
alpha's real install story, and it is the main gap between this candidate and a
turnkey distribution.

## Hosts

| Platform | Status | How it is covered |
| --- | --- | --- |
| macOS arm64 | Verified locally | `./scripts/test-all.sh` (all 12 steps plus replay integrity and the seven binding replays), 30-minute soak, agent load, all three browser engines below |
| Linux x86_64 | CI | `ubuntu-latest` in `all-sdks.yml`, `catalog-sdks.yml`, `native-provider.yml`, `unified-lmp.yml`, `gateway.yml`, `replay.yml`, `cross-platform.yml` |
| Linux arm64 | CI | `ubuntu-24.04-arm` job in `cross-platform.yml`: corpus validation, Rust core, Go SDK, TypeScript SDK, and an explicit shared-library load of `liblingxi_core.so` outside the repository layout |
| Windows x86_64 | CI | `windows-latest` job in `cross-platform.yml`: corpus validation, Rust core, TypeScript SDK, and the C# SDK loading `lingxi_core.dll` through P/Invoke |
| Node.js | Verified | Node 24 in CI; Node 26 locally. The TypeScript suites run on both. |

## Browsers

`sdk/typescript/tests/browser_matrix.mjs` builds nothing itself: it serves the
**built** `dist/` tree plus the repository's conformance fixtures and native
mocks, loads `browser_harness.html`, and runs the harness inside the engine. The
harness imports the published entry points and exercises:

- Model Catalog: decode, provider ordering, search, three-state semantics.
- Native Provider: a JSON completion and an SSE stream.
- Unified Provider: request translation for all nine protocols, response
  normalization, and a typed unsupported-feature error.

It also fails the run if the page logs any console error.

| Engine | Result | Version |
| --- | --- | --- |
| Chromium (Playwright) | 17 checks passed | 159.0.8154.6 |
| WebKit (Playwright) | 17 checks passed | 27.2 |
| Firefox (Playwright) | Blocked on this host — see below | — |
| Google Chrome (system) | 16 checks passed via `browser_check.mjs` | local system build |
| Safari (native) | Not verified | — |

### Why Firefox could not run on this host

Playwright's Firefox build for macOS arm64 downloads as an ad-hoc signed bundle,
and Gatekeeper rejects it:

```
$ codesign -dv ~/Library/Caches/ms-playwright/firefox-1572/firefox/Nightly.app
Signature=adhoc
$ spctl -a -t exec -vv ~/Library/Caches/ms-playwright/firefox-1572/firefox/Nightly.app
code has no resources but signature indicates they must be present
```

Every launch attempt fails with `Could not find profile folder`, with and
without an explicit `TMPDIR`. Re-signing a downloaded browser bundle is a trust
decision that was not made here. Firefox is therefore covered by the
`cross-platform.yml` browser matrix on Linux, and this host's result is
recorded as blocked rather than passed.

WebKit here is Playwright's WebKit build, which is **not** the same as a native
Safari run; the two are recorded separately and native Safari remains
unverified.

## Dynamic library loading outside the repository

Each binding must find the core library without the development layout. The
Rust core is built to `core/target/{debug,release}` and every binding resolves
it in this order: `LINGXI_CORE_LIB`, then the repository-relative candidates.
The `cross-platform.yml` jobs assert that a fresh process can load the library
by absolute path and see the LMP C ABI symbols, on Linux arm64 and Windows.
`scripts/test-all.sh` does the same on macOS through the seven binding replays.

## What is not covered

- Native Safari.
- Firefox on macOS (see above); Firefox on Linux runs in CI.
- Windows arm64.
- Any platform's idle-pool decay or production TLS latency.