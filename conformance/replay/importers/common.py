"""Shared helpers for corpus importers: hashing, layout, index assembly."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CORPORA = ROOT / "conformance" / "replay" / "corpora"
INDEX = ROOT / "conformance" / "replay" / "index.json"

PROTOCOLS = (
    "openai_chat_completions",
    "openai_responses",
    "anthropic_messages",
    "google_gemini",
    "google_vertex_ai",
    "aws_bedrock",
    "azure_openai",
    "ollama",
    "cohere",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def dump_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def corpus_sha256(corpus_dir: Path) -> tuple[str, int]:
    """Stable hash over the corpus files that carry evidence (not the index).

    Newlines are normalised to LF so a checkout that rewrites them cannot change
    the recorded hash; .gitattributes keeps the committed bytes LF as well.
    """
    digest = hashlib.sha256()
    total = 0
    for path in sorted(corpus_dir.rglob("*")):
        if not path.is_file() or path.name == "corpus.json":
            continue
        data = path.read_bytes().replace(b"
", b"
")
        total += len(data)
        digest.update(path.relative_to(corpus_dir).as_posix().encode("utf-8"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest(), total


def _clear(corpus_dir: Path) -> None:
    """Drop files from a previous run so a smaller corpus cannot leave zombies."""
    if not corpus_dir.exists() or corpus_dir.parent != CORPORA:
        return
    for path in sorted(corpus_dir.rglob("*"), reverse=True):
        if path.is_file() or path.is_symlink():
            path.unlink()
        elif path.is_dir():
            path.rmdir()


def write_corpus(corpus_id: str, meta: dict, files: dict[str, object]) -> dict:
    """Write one corpus directory and return its index entry."""
    corpus_dir = CORPORA / corpus_id
    _clear(corpus_dir)
    corpus_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in files.items():
        if name.endswith(".txt"):
            (corpus_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (corpus_dir / name).write_text(payload, encoding="utf-8", newline="\n")
        else:
            dump_json(corpus_dir / name, payload)
    sha, size = corpus_sha256(corpus_dir)
    entry = {"id": corpus_id, **meta, "sha256": sha, "bytes": size}
    dump_json(corpus_dir / "corpus.json", entry)
    return entry


def write_index(entries: list[dict]) -> None:
    entries = sorted(entries, key=lambda item: item["id"])
    dump_json(
        INDEX,
        {"schemaVersion": "1.0", "generatedAt": utc_now(), "entries": entries},
    )
