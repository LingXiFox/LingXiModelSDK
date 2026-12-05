"""Run one language binding's replay dumper and check it against the corpus.

    python3 conformance/replay/bindings/run.py --lang java -- <command...>

The dumper receives the job file path as its last argument and must print
{"results": [{"id", "ok", "value" | "error"}]} on stdout.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jobs import ROOT, build_jobs, check_result  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lang", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = [item for item in args.command if item != "--"]
    if not command:
        raise SystemExit("no dumper command given")

    jobs, expected = build_jobs()
    with tempfile.TemporaryDirectory() as directory:
        jobs_path = Path(directory) / "jobs.json"
        jobs_path.write_text(json.dumps({"schemaVersion": "1.0", "jobs": jobs}), encoding="utf-8")
        completed = subprocess.run(
            command + [str(jobs_path)],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
    if completed.returncode != 0:
        sys.stderr.write(completed.stdout[-4000:] + "\n" + completed.stderr[-4000:] + "\n")
        raise SystemExit(f"{args.lang}: dumper exited {completed.returncode}")

    try:
        payload = json.loads(completed.stdout)
    except ValueError:
        sys.stderr.write(completed.stdout[-4000:] + "\n")
        raise SystemExit(f"{args.lang}: dumper did not print JSON")
    results = {item["id"]: item for item in payload.get("results") or []}

    failures: list[str] = []
    for job in jobs:
        result = results.get(job["id"])
        if result is None:
            failures.append(f"{job['id']}: no result returned")
            continue
        for problem in check_result(job, expected[job["id"]], result):
            failures.append(f"{job['id']}: {problem}")

    if failures:
        print(f"FAIL {args.lang}: {len(failures)} problem(s)", file=sys.stderr)
        for failure in failures[:40]:
            print("  " + failure, file=sys.stderr)
        raise SystemExit(1)
    kinds = {}
    for job in jobs:
        kinds[job["kind"]] = kinds.get(job["kind"], 0) + 1
    print(f"ok  {args.lang}  {len(jobs)} replay jobs  " + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())))


if __name__ == "__main__":
    main()