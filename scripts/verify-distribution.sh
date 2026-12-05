#!/usr/bin/env bash
# Distribution acceptance: build each candidate artifact, install it into an
# empty project outside the repository, and run the consumer checks through the
# SDK's public API against the Phase 9 replay server. No API key is used.
#
# Usage: ./scripts/verify-distribution.sh [--only <language>] [language...]
#
# Languages: typescript python go rust swift java kotlin csharp dart cpp
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONSUMER="$ROOT/conformance/consumer"
WORK="$(mktemp -d)"
LOG="$WORK/replay.log"
RESULTS="$WORK/results.txt"
: >"$RESULTS"

cleanup() {
  [ -n "${SERVER_PID:-}" ] && kill -TERM "$SERVER_PID" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

LANGS=()
ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --only) ONLY="$2"; shift 2 ;;
    *) LANGS+=("$1"); shift ;;
  esac
done
if [ ${#LANGS[@]} -eq 0 ]; then
  LANGS=(typescript python go rust swift java kotlin csharp dart cpp)
fi
if [ -n "$ONLY" ]; then
  LANGS=("$ONLY")
fi

echo "== building the Rust core"
(cd "$ROOT/core" && cargo build --quiet --locked)
CORE_LIB_NAME="liblingxi_core.so"; [ "$(uname -s)" = "Darwin" ] && CORE_LIB_NAME="liblingxi_core.dylib"
export LINGXI_CORE_LIB="$ROOT/core/target/debug/$CORE_LIB_NAME"
export LINGXI_CONSUMER_CATALOG="$ROOT/conformance/catalog/fixtures/v2_catalog.json"
export LINGXI_CONSUMER_REGISTRY="$ROOT/registry/registry.json"

echo "== starting the replay upstream"
python3 "$ROOT/conformance/replay/server/replay_server.py" \
  --corpus "$ROOT/conformance/replay/corpora/anthropic-claude-code-wire-stream" \
  --port 0 >"$LOG" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 100); do
  grep -q '^base=' "$LOG" 2>/dev/null && break
  sleep 0.1
done
export LINGXI_CONSUMER_UPSTREAM="$(sed -n 's/^base=//p' "$LOG" | head -1)"
echo "   upstream: $LINGXI_CONSUMER_UPSTREAM"

record() {
  printf '%s %s\n' "$1" "$2" >>"$RESULTS"
  echo "   $1: $2"
}

run_typescript() {
  local dir="$WORK/typescript"
  mkdir -p "$dir"
  (cd "$ROOT/sdk/typescript" && npm pack --pack-destination "$dir" >/dev/null)
  (cd "$dir" && npm init -y >/dev/null && npm install ./lingxifox-model-sdk-*.tgz >/dev/null)
  cp "$CONSUMER/typescript/consumer.mjs" "$dir/consumer.mjs"
  (cd "$dir" && node consumer.mjs) && record typescript PASS || record typescript FAIL
}

run_python() {
  local dir="$WORK/python"
  mkdir -p "$dir"
  (cd "$ROOT/sdk/python" && python3 -m pip wheel . --no-deps --no-build-isolation -w "$dir" >/dev/null 2>&1)
  python3 -m venv "$dir/venv"
  "$dir/venv/bin/pip" install --quiet "$dir"/lingxi_model_sdk-*.whl
  cp "$CONSUMER/python/consumer.py" "$dir/consumer.py"
  (cd "$dir" && "$dir/venv/bin/python" consumer.py) && record python PASS || record python FAIL
}

run_go() {
  local dir="$WORK/go"
  mkdir -p "$dir"
  cp "$CONSUMER/go/main.go" "$dir/main.go"
  sed "s|REPO|$ROOT|" "$CONSUMER/go/go.mod" >"$dir/go.mod"
  (cd "$dir" && go mod tidy >/dev/null 2>&1 && go run .) && record go PASS || record go FAIL
}

run_rust() {
  local dir="$WORK/rust"
  mkdir -p "$dir/src"
  sed "s|REPO|$ROOT|g" "$CONSUMER/rust/Cargo.toml" >"$dir/Cargo.toml"
  cp "$CONSUMER/rust/src/main.rs" "$dir/src/main.rs"
  (cd "$dir" && cargo run --quiet) && record rust PASS || record rust FAIL
}

run_swift() {
  local dir="$WORK/swift"
  mkdir -p "$dir/Sources/Consumer"
  sed "s|REPO|$ROOT|g" "$CONSUMER/swift/Package.swift" >"$dir/Package.swift"
  cp "$CONSUMER/swift/Sources/Consumer/main.swift" "$dir/Sources/Consumer/main.swift"
  (cd "$dir" && swift run) && record swift PASS || record swift FAIL
}

run_java() {
  local dir="$WORK/java"
  mkdir -p "$dir"
  (cd "$ROOT/sdk/java" && rm -rf "$dir/classes" && mkdir -p "$dir/classes" &&
    javac --release 22 -d "$dir/classes" src/main/java/cn/lingxifox/modelsdk/*.java &&
    jar cf "$dir/lingxi-model-sdk.jar" -C "$dir/classes" .)
  cp "$CONSUMER/java/Consumer.java" "$dir/Consumer.java"
  (cd "$dir" && javac --release 22 -cp lingxi-model-sdk.jar Consumer.java &&
    java --enable-native-access=ALL-UNNAMED -cp "lingxi-model-sdk.jar:." Consumer) \
    && record java PASS || record java FAIL
}

run_kotlin() {
  local dir="$WORK/kotlin"
  mkdir -p "$dir"
  (cd "$ROOT/sdk/kotlin" && kotlinc -jvm-target 22 -d "$dir/classes" src/cn/lingxifox/modelsdk/*.kt 2>/dev/null &&
    jar cf "$dir/lingxi-kotlin.jar" -C "$dir/classes" .)
  cp "$CONSUMER/kotlin/Consumer.kt" "$dir/Consumer.kt"
  (cd "$dir" && kotlinc -jvm-target 22 -cp lingxi-kotlin.jar Consumer.kt -include-runtime -d consumer.jar 2>/dev/null &&
    java --enable-native-access=ALL-UNNAMED -cp "lingxi-kotlin.jar:consumer.jar" ConsumerKt) \
    && record kotlin PASS || record kotlin FAIL
}

run_csharp() {
  local dir="$WORK/csharp"
  mkdir -p "$dir"
  (cd "$ROOT/sdk/csharp/LingXiModelSDK" && dotnet pack -c Release -o "$dir" >/dev/null)
  cp "$CONSUMER/csharp/Consumer.csproj" "$dir/Consumer.csproj"
  cp "$CONSUMER/csharp/Program.cs" "$dir/Program.cs"
  (cd "$dir" && dotnet add package LingXiModelSDK --source "$dir" --prerelease >/dev/null 2>&1 &&
    dotnet run -c Release) && record csharp PASS || record csharp FAIL
}

run_dart() {
  local dir="$WORK/dart"
  mkdir -p "$dir/bin"
  sed "s|REPO|$ROOT|g" "$CONSUMER/dart/pubspec.yaml" >"$dir/pubspec.yaml"
  cp "$CONSUMER/dart/bin/consumer.dart" "$dir/bin/consumer.dart"
  (cd "$dir" && dart pub get >/dev/null && dart run bin/consumer.dart) \
    && record dart PASS || record dart FAIL
}

run_cpp() {
  local dir="$WORK/cpp"
  mkdir -p "$dir"
  sed "s|REPO|$ROOT|g" "$CONSUMER/cpp/CMakeLists.txt" >"$dir/CMakeLists.txt"
  cp "$CONSUMER/cpp/consumer.cpp" "$dir/consumer.cpp"
  (cd "$dir" && cmake -S . -B build \
      -DCMAKE_PREFIX_PATH="$ROOT/sdk/cpp" \
      -DCMAKE_BUILD_RPATH="$ROOT/core/target/debug" \
      -DCMAKE_INSTALL_RPATH="$ROOT/core/target/debug" >/dev/null 2>&1 &&
    cmake --build build 2>&1 | tail -20 && ./build/consumer) \
    && record cpp PASS || record cpp FAIL
}

for lang in "${LANGS[@]}"; do
  echo "== $lang"
  case "$lang" in
    typescript) run_typescript ;;
    python) run_python ;;
    go) run_go ;;
    rust) run_rust ;;
    swift) run_swift ;;
    java) run_java ;;
    kotlin) run_kotlin ;;
    csharp) run_csharp ;;
    dart) run_dart ;;
    cpp) run_cpp ;;
    *) echo "unknown language $lang" >&2; exit 2 ;;
  esac
done

echo "== downstream agent loop"
# Two upstreams, because no single recorded session contains both a tool
# roundtrip and a text-only final turn.
AGENT_TS="$WORK/agent-ts"
mkdir -p "$AGENT_TS"
(cd "$ROOT/sdk/typescript" && npm pack --pack-destination "$AGENT_TS" >/dev/null)
(cd "$AGENT_TS" && npm init -y >/dev/null && npm install ./lingxifox-model-sdk-*.tgz >/dev/null)
cp "$CONSUMER/typescript/agent.mjs" "$AGENT_TS/agent.mjs"

run_agent() {
  local corpus="$1"
  local agent_expect="$2"
  local agent_protocol="$3"
  local agent_model="$4"
  local log="$WORK/agent-$agent_expect.log"
  python3 "$ROOT/conformance/replay/server/replay_server.py" \
    --corpus "$ROOT/conformance/replay/corpora/$corpus" --port 0 >"$log" 2>&1 &
  local pid=$!
  for _ in $(seq 1 100); do
    grep -q '^base=' "$log" 2>/dev/null && break
    sleep 0.1
  done
  local url
  url="$(sed -n 's/^base=//p' "$log" | head -1)"
  if (cd "$AGENT_TS" && LINGXI_CONSUMER_UPSTREAM="$url" LINGXI_AGENT_EXPECT="$agent_expect" \
      LINGXI_AGENT_PROTOCOL="$agent_protocol" LINGXI_AGENT_MODEL="$agent_model" \
      node agent.mjs >/dev/null); then
    record "agent-$agent_expect" PASS
  else
    record "agent-$agent_expect" FAIL
  fi
  kill -TERM "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}

run_agent anthropic-claude-code-wire-stream tools anthropic_messages claude-opus-5-5
run_agent openai-codex-session-stream final openai_responses gpt-6.1-sol

echo
echo "== distribution summary"
FAILED=0
for lang in "${LANGS[@]}"; do
  status="$(awk -v l="$lang" '$1==l {print $2}' "$RESULTS")"
  printf '%-12s %s\n' "$lang" "${status:-MISSING}"
  [ "${status:-MISSING}" = "PASS" ] || FAILED=1
done
if [ "$FAILED" -ne 0 ]; then
  echo "distribution acceptance FAILED" >&2
  exit 1
fi
echo "distribution acceptance passed for ${#LANGS[@]} language(s)"