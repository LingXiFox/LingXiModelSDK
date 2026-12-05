"""Validate the replay corpus index and every corpus directory.

This is the integrity gate before any SDK replays a corpus: it proves the
index is well formed, the content hash matches, every referenced file exists,
and — most importantly — that each turn's recorded expectation agrees with the
independent reference model rather than with the implementation under test.

Dependency-free on purpose: it must run in CI next to the SDK suites.

    python3 conformance/replay/validate.py [--quiet]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "importers"))

import reference  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REPLAY = ROOT / "conformance" / "replay"
CORPORA = REPLAY / "corpora"
INDEX = REPLAY / "index.json"

PROTOCOLS = {
    "openai_chat_completions",
    "openai_responses",
    "anthropic_messages",
    "google_gemini",
    "google_vertex_ai",
    "aws_bedrock",
    "azure_openai",
    "ollama",
    "cohere",
}
EVIDENCE = {"wire_replay", "session_replay", "synthetic_mock"}
SOURCE_KINDS = {"local_harness_capture", "harness_session_store", "hand_authored", "spec_derived"}
REDACTIONS = {"none", "text_and_ids", "text_ids_and_opaque"}
COMPLETENESS = {
    "request": {"exact", "reconstructed", "absent"},
    "response": {"exact", "normalized", "absent"},
    "stream": {"exact", "reconstructed", "absent"},
}
FRAMINGS = {"none", "sse", "ndjson", "amazon_eventstream"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,120}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

# Evidence that must never be claimed for a class that cannot support it.
CLAIM_RULES = {
    "session_replay": {"response": {"normalized", "absent"}},
    "wire_replay": {"response": {"exact"}, "request": {"exact", "reconstructed"}},
    "synthetic_mock": {},
}


class Problems:
    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, where: str, message: str) -> None:
        self.items.append(f"{where}: {message}")

    def check(self, condition: bool, where: str, message: str) -> bool:
        if not condition:
            self.add(where, message)
        return condition


def corpus_sha256(corpus_dir: Path) -> tuple[str, int]:
    """Hash the corpus bytes with newlines normalised to LF.

    A checkout that rewrites newlines must not invalidate a corpus hash: the
    evidence is the content, not the line-ending convention. .gitattributes
    keeps the files byte-identical, and this keeps a stray CRLF from failing a
    clean Windows checkout for a reason unrelated to the corpus.
    """
    digest = hashlib.sha256()
    total = 0
    for path in sorted(corpus_dir.rglob("*")):
        if not path.is_file() or path.name == "corpus.json":
            continue
        data = path.read_bytes().replace(b"\r\n", b"\n")
        total += len(data)
        digest.update(path.relative_to(corpus_dir).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest(), total


def validate_entry(entry: dict, where: str, problems: Problems) -> None:
    for key in ("id", "protocol", "evidenceClass", "source", "completeness", "capabilities", "framing", "stream", "files", "sha256"):
        problems.check(key in entry, where, f"missing {key}")
    if problems.items and not all(key in entry for key in ("id", "protocol", "evidenceClass", "source", "completeness", "files", "sha256")):
        return

    corpus_id = entry["id"]
    problems.check(bool(ID_RE.match(corpus_id)), where, f"invalid id {corpus_id!r}")
    problems.check(entry["protocol"] in PROTOCOLS, where, f"unknown protocol {entry['protocol']!r}")
    problems.check(entry["evidenceClass"] in EVIDENCE, where, f"unknown evidenceClass {entry['evidenceClass']!r}")
    problems.check(entry["framing"] in FRAMINGS, where, f"unknown framing {entry['framing']!r}")
    problems.check(isinstance(entry["stream"], bool), where, "stream must be a bool")
    problems.check(bool(SHA_RE.match(entry["sha256"])), where, "sha256 must be 64 lowercase hex chars")

    source = entry["source"]
    problems.check(source.get("kind") in SOURCE_KINDS, where, f"unknown source.kind {source.get('kind')!r}")
    problems.check(source.get("redaction") in REDACTIONS, where, f"unknown source.redaction {source.get('redaction')!r}")
    problems.check(bool(source.get("harness")), where, "source.harness must be non-empty")
    problems.check(bool(source.get("collectedAt")), where, "source.collectedAt is required")

    completeness = entry["completeness"]
    for key, allowed in COMPLETENESS.items():
        problems.check(completeness.get(key) in allowed, where, f"invalid completeness.{key} {completeness.get(key)!r}")

    # A harness-normalized session can never prove an exact provider response,
    # and only an exact response can back a wire replay claim.
    for key, allowed in CLAIM_RULES.get(entry["evidenceClass"], {}).items():
        problems.check(
            completeness.get(key) in allowed,
            where,
            f"evidenceClass {entry['evidenceClass']} cannot claim completeness.{key}={completeness.get(key)!r}",
        )
    if entry["evidenceClass"] == "session_replay":
        problems.check(
            source.get("kind") == "harness_session_store",
            where,
            "session_replay must come from a harness session store",
        )
    if entry["stream"]:
        problems.check(entry["framing"] != "none", where, "stream=true requires a framing")
        # A stream can be exact (captured bytes) or reconstructed (spec-derived).
        # Either way it must be declared; wire_replay is separately pinned to
        # exact below so a rebuilt stream can never masquerade as wire traffic.
        problems.check(
            completeness.get("stream") in ("exact", "reconstructed"),
            where,
            "stream=true requires completeness.stream in {exact, reconstructed}",
        )
        if entry["evidenceClass"] == "wire_replay":
            problems.check(
                completeness.get("stream") == "exact",
                where,
                "wire_replay stream must be completeness.stream=exact",
            )

    corpus_dir = CORPORA / corpus_id
    if not problems.check(corpus_dir.is_dir(), where, f"missing directory {corpus_dir.relative_to(ROOT)}"):
        return
    problems.check(
        json.loads((corpus_dir / "corpus.json").read_text(encoding="utf-8")) == entry,
        where,
        "corpus.json does not match the index entry",
    )
    scan_privacy(corpus_dir, where, problems)
    check_capability_claims(corpus_dir, entry, where, problems)
    sha, size = corpus_sha256(corpus_dir)
    problems.check(sha == entry["sha256"], where, "content hash mismatch (corpus edited without re-import)")
    problems.check(size == entry.get("bytes", size), where, f"byte count mismatch {size} != {entry.get('bytes')}")

    turns = entry["files"].get("turns") or []
    problems.check(bool(turns), where, "corpus has no turns")
    problems.check(entry.get("turnCount", len(turns)) == len(turns), where, "turnCount disagrees with files.turns")

    expectations_path = entry["files"].get("expectations")
    recorded = {}
    if expectations_path:
        path = corpus_dir / expectations_path
        if problems.check(path.is_file(), where, f"missing {expectations_path}"):
            doc = json.loads(path.read_text(encoding="utf-8"))
            recorded = {item["index"]: item for item in doc.get("turns") or []}
            problems.check(doc.get("protocol") == entry["protocol"], where, "expectations protocol mismatch")

    for turn in turns:
        index = turn.get("index")
        turn_where = f"{corpus_id}/turn {index}"
        request_path = corpus_dir / turn["request"]
        response_path = corpus_dir / turn["response"]
        if not problems.check(request_path.is_file(), turn_where, f"missing {turn['request']}"):
            continue
        if not problems.check(response_path.is_file(), turn_where, f"missing {turn['response']}"):
            continue

        provider_request = json.loads(request_path.read_text(encoding="utf-8"))
        provider_response = json.loads(response_path.read_text(encoding="utf-8"))
        problems.check(isinstance(provider_request, dict), turn_where, "request must be a JSON object")
        problems.check(isinstance(provider_response, dict), turn_where, "response must be a JSON object")

        # Independent reference: separate code, transcribed from the spec.
        try:
            expected = json.loads((request_path.parent / f"{request_path.name.replace('.request.json', '.expected.json')}").read_text(encoding="utf-8"))
        except FileNotFoundError:
            problems.add(turn_where, "missing .expected.json")
            continue

        try:
            normalized = reference.normalize_response(entry["protocol"], provider_response)
        except NotImplementedError:
            problems.add(turn_where, f"no independent reference for {entry['protocol']}")
            continue
        except Exception as exc:  # surface the real reason instead of a bare crash
            problems.add(turn_where, f"reference normalize failed: {exc}")
            continue

        for key in ("content", "usage", "id", "model", "finishReason"):
            problems.check(
                normalized.get(key) == expected["response"].get(key),
                turn_where,
                f"reference normalize disagrees on {key}",
            )

        if recorded:
            item = recorded.get(index)
            problems.check(item is not None, turn_where, "turn missing from expectations.json")
            if item:
                problems.check(item.get("request") == turn["request"], turn_where, "expectations request path mismatch")
                problems.check(item.get("response") == turn["response"], turn_where, "expectations response path mismatch")

        # Streaming turn: the recorded frames, folded with the INDEPENDENT
        # reference stream model, must reproduce the stored expectedStream.
        frames_name = turn.get("streamFrames")
        if frames_name:
            frames_path = corpus_dir / frames_name
            if problems.check(frames_path.is_file(), turn_where, f"missing {frames_name}"):
                frames = json.loads(frames_path.read_text(encoding="utf-8"))
                expected_stream = (recorded.get(index) or {}).get("expectedStream")
                if problems.check(expected_stream is not None, turn_where, "stream turn missing expectedStream"):
                    try:
                        folded = reference.summarize_stream(
                            reference.stream_events(entry["protocol"], frames)
                        )
                    except NotImplementedError:
                        problems.add(turn_where, f"no independent stream reference for {entry['protocol']}")
                    except Exception as exc:
                        problems.add(turn_where, f"reference stream failed: {exc}")
                    else:
                        problems.check(
                            folded == expected_stream,
                            turn_where,
                            "reference stream fold disagrees with expectedStream",
                        )

        lmp_path = request_path.parent / request_path.name.replace(".request.json", ".lmp.json")
        if lmp_path.is_file():
            lmp = json.loads(lmp_path.read_text(encoding="utf-8"))
            try:
                translated = reference.canonical_request(
                    entry["protocol"], reference.translate_request(entry["protocol"], lmp)
                )
            except NotImplementedError:
                continue
            except Exception as exc:
                problems.add(turn_where, f"reference translate failed: {exc}")
                continue
            problems.check(translated == provider_request, turn_where, "reference translate disagrees with recorded request")


PRIVACY_PATTERNS = {
    # Corpus files are JSON, so a Windows path appears with an escaped
    # backslash; a single backslash is a JSON escape and must not match.
    "absolute path": re.compile(r"/Users/|/home/|/Volumes/|[A-Za-z]:\\\\"),
    "credential": re.compile(r"sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{16,}|AKIA[0-9A-Z]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[abprs]-[A-Za-z0-9]{10,}"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "auth header": re.compile(r"(?i)\bauthorization\b|\bx-api-key\b|\bcookie\b"),
}


def scan_privacy(corpus_dir: Path, where: str, problems: Problems) -> None:
    """Refuse a corpus that still carries anything an importer must have stripped."""
    for path in sorted(corpus_dir.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for name, pattern in PRIVACY_PATTERNS.items():
            match = pattern.search(text)
            if match:
                snippet = text[max(0, match.start() - 30) : match.end() + 30].replace("\n", " ")
                problems.add(where, f"{path.name} still contains a {name}: {snippet!r}")


def check_capability_claims(corpus_dir: Path, entry: dict, where: str, problems: Problems) -> None:
    """A capability may only be claimed if the redacted corpus really shows it."""
    if "unicode_multibyte" not in entry["capabilities"]:
        return
    for path in sorted(corpus_dir.rglob("*.json")):
        if any(ord(char) > 127 for char in path.read_text(encoding="utf-8", errors="replace")):
            return
    problems.add(where, "claims unicode_multibyte but no corpus file contains non-ASCII text")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    problems = Problems()
    if not INDEX.is_file():
        raise SystemExit(f"missing {INDEX.relative_to(ROOT)}")
    index = json.loads(INDEX.read_text(encoding="utf-8"))
    problems.check(index.get("schemaVersion") == "1.0", "index", "schemaVersion must be 1.0")
    entries = index.get("entries") or []
    problems.check(bool(entries), "index", "no corpora recorded")
    ids = set()
    for entry in entries:
        where = entry.get("id", "<unnamed>")
        problems.check(where not in ids, where, "duplicate id")
        ids.add(where)
        validate_entry(entry, where, problems)

    # A corpus directory nobody indexed is dead weight and hides stale exports.
    on_disk = {path.name for path in CORPORA.iterdir() if path.is_dir()} if CORPORA.is_dir() else set()
    for extra in sorted(on_disk - ids):
        problems.add(extra, "corpus directory is not in index.json")

    if problems.items:
        print(f"FAIL: {len(problems.items)} problem(s)", file=sys.stderr)
        for item in problems.items:
            print("  " + item, file=sys.stderr)
        raise SystemExit(1)
    total_turns = sum(len(entry["files"]["turns"]) for entry in entries)
    if not args.quiet:
        for entry in entries:
            print(f"ok  {entry['id']}  {entry['protocol']}  {entry['evidenceClass']}  {len(entry['files']['turns'])} turns  {entry.get('bytes', 0)} bytes")
        print(f"ok  {len(entries)} corpora, {total_turns} turns")


if __name__ == "__main__":
    main()