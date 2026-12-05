"""Collect the upstream errors Antigravity recorded, as redacted evidence.

Real agent runs fail in ways fixtures rarely cover: quota exhaustion with a
reset window, a 502 served as an HTML page, connection resets mid-stream,
dial timeouts and an unexpected EOF. The transcripts keep those strings, so
they are collected here with their occurrence counts, scrubbed of addresses and
truncated bodies, and written to conformance/replay/evidence/upstream-errors.json
for the error-classification tests to assert against.

    python3 conformance/replay/importers/collect_upstream_errors.py
"""

from __future__ import annotations

import collections
import glob
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import ROOT, utc_now  # noqa: E402

BRAIN = "~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl"
OUT = ROOT / "conformance" / "replay" / "evidence" / "upstream-errors.json"

IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
HTML = re.compile(r"<!DOCTYPE html>.*", re.IGNORECASE | re.DOTALL)

CATEGORIES = (
    ("rate_limit", re.compile(r"code 429|RESOURCE_EXHAUSTED|quota", re.IGNORECASE)),
    ("server_unavailable", re.compile(r"code 503|UNAVAILABLE", re.IGNORECASE)),
    ("gateway_error", re.compile(r"code 502", re.IGNORECASE)),
    ("timeout", re.compile(r"timeout|timed out", re.IGNORECASE)),
    ("connection_reset", re.compile(r"connection reset", re.IGNORECASE)),
    ("broken_pipe", re.compile(r"broken pipe", re.IGNORECASE)),
    ("unexpected_eof", re.compile(r"unexpected EOF|:\s*EOF\b", re.IGNORECASE)),
    ("model_output_error", re.compile(r"model output error", re.IGNORECASE)),
)


def scrub(text: str) -> str:
    text = IP.sub("<address>", text)
    text = HTML.sub("<html error page>", text)
    return text[:280]


def categorize(text: str) -> str:
    for name, pattern in CATEGORIES:
        if pattern.search(text):
            return name
    return "other"


def main() -> None:
    counts: collections.Counter[str] = collections.Counter()
    samples: dict[str, str] = {}
    attempts: collections.Counter[str] = collections.Counter()
    total = 0
    for path in sorted(glob.glob(os.path.expanduser(BRAIN))):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("type") != "ERROR_MESSAGE" or not record.get("error"):
                continue
            raw = str(record["error"])
            total += 1
            category = categorize(raw)
            counts[category] += 1
            samples.setdefault(category, scrub(raw))
            match = re.search(r"attempt (\d+)", raw)
            if match:
                attempts[match.group(1)] += 1

    document = {
        "schemaVersion": "1.0",
        "generatedAt": utc_now(),
        "source": {
            "kind": "harness_session_store",
            "harness": "antigravity-cli",
            "originPath": "$HOME/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl",
            "redaction": "addresses_scrubbed_bodies_truncated",
        },
        "totalErrors": total,
        "retryAttempts": dict(sorted(attempts.items())),
        "categories": [
            {"category": name, "occurrences": counts[name], "sample": samples[name]}
            for name in sorted(counts)
        ],
        "notes": (
            "Error strings as the harness recorded them, not provider HTTP bodies. Addresses are "
            "replaced and HTML error pages truncated. Categories drive the error-classification "
            "tests; the retry-attempt histogram shows the harness retried transport failures up to "
            "eight times, which is why a single truncated stream must never be reported as a clean end."
        ),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total": total, "categories": dict(counts)}, indent=1))


if __name__ == "__main__":
    main()