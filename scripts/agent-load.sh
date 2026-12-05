#!/usr/bin/env bash
# Agent-shaped load: throughput, latency percentiles and resource use at
# 1 / 8 / 32 / 128 concurrency against an instant loopback upstream.
#
# Usage: ./scripts/agent-load.sh [seconds-per-level] [output.json]
#
# The upstream answers with no pacing, and the driver also measures a raw HTTP
# baseline for the same payload, so SDK overhead is reported as a difference
# instead of an assumption.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECONDS_PER_LEVEL="${1:-20}"
OUT="${2:-$ROOT/docs/agent-load.json}"
LOG="$(mktemp)"

(cd "$ROOT/core" && cargo build --quiet --locked --example agent_load)

python3 "$ROOT/conformance/load/load_server.py" --port 0 >"$LOG" 2>&1 &
SERVER_PID=$!
stop_server() {
  kill -TERM "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
  rm -f "$LOG"
}
trap stop_server EXIT

for _ in $(seq 1 100); do
  if grep -q '"url"' "$LOG" 2>/dev/null; then
    break
  fi
  sleep 0.1
done
URL="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"])' "$LOG")"
echo "load upstream: $URL (${SECONDS_PER_LEVEL}s per level)"

: >"$OUT"
echo '[' >>"$OUT"
FIRST=1
FAILED=0
for CONCURRENCY in 1 8 32 128; do
  echo "== concurrency $CONCURRENCY"
  set +e
  RESULT="$(LINGXI_LOAD_URL="$URL" LINGXI_LOAD_CONCURRENCY="$CONCURRENCY" \
    LINGXI_LOAD_SECONDS="$SECONDS_PER_LEVEL" \
    "$ROOT/core/target/debug/examples/agent_load")"
  STATUS=$?
  set -e
  if [ "$STATUS" -ne 0 ]; then
    FAILED=1
    echo "   level $CONCURRENCY reported failures"
  fi
  if [ "$FIRST" -eq 0 ]; then
    echo ',' >>"$OUT"
  fi
  FIRST=0
  printf '%s' "$RESULT" >>"$OUT"
done
echo ']' >>"$OUT"
stop_server
trap - EXIT

python3 - "$OUT" <<'PY'
import json, sys
levels = json.load(open(sys.argv[1]))
print(f"{'conc':>5} {'rps':>10} {'sdk p50':>9} {'sdk p95':>9} {'sdk p99':>9} {'raw p50':>9} {'overhead p50':>13} {'cancel p50':>11} {'rss KiB':>12} {'fds':>7}")
for level in levels:
    sdk = level["sdkCompletion"]
    raw = level["rawHttpBaseline"]
    cancel = level["sdkCancel"]
    rss = level["rssKiB"]
    fds = level["openFds"]
    overhead = sdk["p50_us"] - raw["p50_us"]
    print(f"{level['concurrency']:>5} {level['requestsPerSecond']:>10.0f} {sdk['p50_us']:>9} {sdk['p95_us']:>9} {sdk['p99_us']:>9} {raw['p50_us']:>9} {overhead:>13} {cancel['p50_us']:>11} {str(rss['start'])+'->'+str(rss['end']):>12} {str(fds['start'])+'->'+str(fds['end']):>7}")
print(f"\nwrote {sys.argv[1]}")
PY
if [ "$FAILED" -ne 0 ]; then
  echo "agent load reported failures; see $OUT" >&2
  exit 1
fi