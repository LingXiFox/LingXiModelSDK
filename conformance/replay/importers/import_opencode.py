"""Import harness-normalized OpenCode sessions as Session Replay corpora.

OpenCode stores, per assistant message, the provider response id, finish
reason, token accounting and the ordered parts it rendered (reasoning, text,
tool calls with their arguments and results). What it does NOT store is the
provider's HTTP body: headers, raw bytes and the wire-level JSON envelope are
gone. So this corpus is Session Replay, never Wire Replay, and every turn is
marked `completeness.response = "normalized"`.

The expectation for each turn is derived from the harness record itself (what
the model actually produced), then cross-checked against the provider-shaped
payload this importer rebuilds for the replay server. If the two disagree the
import fails, because that would mean the reconstruction invented something.

Run locally:  python3 conformance/replay/importers/import_opencode.py
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reference  # noqa: E402
from common import write_corpus, write_index, utc_now  # noqa: E402
from redact import IdMap, opaque_placeholder, redact_text, scrub_credentials, scrub_paths  # noqa: E402

DEFAULT_DB = "~/.local/share/opencode/opencode.db"


def _home_relative(path: str) -> str:
    home = Path(os.path.expanduser("~"))
    try:
        return "$HOME/" + Path(path).expanduser().resolve().relative_to(home).as_posix()
    except ValueError:
        return "<local>/" + Path(path).name


def open_db(path: Path) -> sqlite3.Connection:
    # Read-only: the live harness may be writing while this runs.
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def pick_session(db: sqlite3.Connection, wanted: str | None) -> dict:
    if wanted:
        row = db.execute(
            "select id, title, directory, version, model from session_v2 where id = ?", (wanted,)
        ).fetchone()
        if row is None:
            raise SystemExit(f"session {wanted} not found")
        return {"id": row[0], "title": row[1], "directory": row[2], "version": row[3], "model": json.loads(row[4] or "{}")}
    row = db.execute(
        """
        select s.id, s.title, s.directory, s.version, s.model, count(p.rowid) as parts
        from session_v2 s
        join session_message m on m.session_id = s.id
        join session_part p on p.message_id = m.id
        where m.type = 'assistant'
        group by s.id
        order by parts desc
        limit 1
        """
    ).fetchone()
    if row is None:
        raise SystemExit("no OpenCode session with assistant parts found")
    return {"id": row[0], "title": row[1], "directory": row[2], "version": row[3], "model": json.loads(row[4] or "{}")}


def load_timeline(db: sqlite3.Connection, session_id: str) -> list[dict]:
    messages = db.execute(
        "select id, type, seq, data from session_message where session_id = ? order by seq", (session_id,)
    ).fetchall()
    timeline: list[dict] = []
    for message_id, kind, seq, raw in messages:
        data = json.loads(raw)
        if kind == "user":
            text = data.get("text") or ""
            if text.strip():
                timeline.append({"kind": "user", "seq": seq, "text": text})
        elif kind == "assistant":
            parts = [
                {"ordinal": ordinal, "type": part_type, "call_id": call_id, "data": json.loads(part)}
                for ordinal, part_type, call_id, part in db.execute(
                    "select ordinal, type, call_id, data from session_part where message_id = ? order by ordinal",
                    (message_id,),
                )
            ]
            timeline.append(
                {
                    "kind": "assistant",
                    "seq": seq,
                    "finish": data.get("finish"),
                    "tokens": data.get("tokens") or {},
                    "native": data.get("native") or {},
                    "model": (data.get("model") or {}).get("id"),
                    "parts": parts,
                }
            )
        # synthetic/idle/system/compaction messages carry harness state, not model output.
    return timeline


def _tool_state(part: dict) -> dict:
    state = part.get("state") or {}
    return state if isinstance(state, dict) else {}


def _result_text(state: dict) -> str:
    content = state.get("content")
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text") or "")
            elif isinstance(item, str):
                parts.append(item)
    joined = "\n".join(parts)
    return redact_text(scrub_credentials(scrub_paths(joined)))


def _redact_value(value):
    if isinstance(value, str):
        return redact_text(scrub_credentials(scrub_paths(value)))
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def session_message(entry: dict, ids: IdMap) -> dict:
    """The LMP message the harness actually saw for one timeline entry."""
    if entry["kind"] == "user":
        return {"role": "user", "content": [{"type": "text", "text": redact_text(scrub_credentials(scrub_paths(entry["text"])))}]}
    blocks: list[dict] = []
    for part in entry["parts"]:
        data = part["data"]
        kind = part["type"]
        if kind == "reasoning":
            block = {"type": "thinking", "thinking": redact_text(data.get("text") or "")}
            encrypted = (data.get("native") or {}).get("reasoningEncryptedContent")
            if encrypted:
                block["signature"] = opaque_placeholder(encrypted, "enc")
            blocks.append(block)
        elif kind == "text":
            text = redact_text(scrub_credentials(scrub_paths(data.get("text") or "")))
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind == "tool":
            state = _tool_state(data)
            blocks.append(
                {
                    "type": "tool_call",
                    "id": ids.map(data.get("id") or part["call_id"] or "", "call"),
                    "name": data.get("name") or "",
                    "arguments": _redact_value(state.get("input") or {}),
                }
            )
    return {"role": "assistant", "content": blocks}


def session_response(entry: dict, ids: IdMap) -> dict:
    """The response the harness recorded, in LMP terms, derived from its own parts."""
    content: list[dict] = []
    for part in entry["parts"]:
        data = part["data"]
        kind = part["type"]
        if kind == "reasoning":
            block = {"type": "thinking", "thinking": redact_text(data.get("text") or "")}
            encrypted = (data.get("native") or {}).get("reasoningEncryptedContent")
            if encrypted:
                block["signature"] = opaque_placeholder(encrypted, "enc")
            content.append(block)
        elif kind == "text":
            text = redact_text(scrub_credentials(scrub_paths(data.get("text") or "")))
            if text:
                content.append({"type": "text", "text": text})
        elif kind == "tool":
            state = _tool_state(data)
            content.append(
                {
                    "type": "tool_call",
                    "id": ids.map(data.get("id") or part["call_id"] or "", "call"),
                    "name": data.get("name") or "",
                    "arguments": _redact_value(state.get("input") or {}),
                }
            )
    tokens = entry["tokens"]
    cache = tokens.get("cache") or {}
    usage = {
        "inputTokens": int(tokens.get("input") or 0),
        "outputTokens": int(tokens.get("output") or 0),
        "totalTokens": int(tokens.get("input") or 0) + int(tokens.get("output") or 0),
        "reasoningTokens": int(tokens.get("reasoning") or 0),
        "cacheReadTokens": int(cache.get("read") or 0),
        # OpenCode fills a missing counter with 0; treat 0 as unreported so the
        # corpus never claims the provider said "no cache write".
        "cacheWriteTokens": int(cache.get("write") or 0) or None,
    }
    return {
        "id": entry["native"].get("responseId"),
        "model": entry.get("model"),
        "content": content,
        "finishReason": entry.get("finish"),
        "usage": usage,
    }


def provider_payload(entry: dict, ids: IdMap) -> dict:
    """Rebuild the Responses-API envelope from the harness record.

    Every field here comes from something the harness stored; nothing is
    invented. The result is what a Responses-API client would have received
    minus the parts the harness never persisted (metadata, service tier
    details, reasoning summaries, transport headers).
    """
    output: list[dict] = []
    for part in entry["parts"]:
        data = part["data"]
        kind = part["type"]
        native = data.get("native") or {}
        if kind == "reasoning":
            text = redact_text(data.get("text") or "")
            item: dict = {
                "type": "reasoning",
                "id": native.get("itemId") or "",
                "summary": [{"type": "summary_text", "text": text}] if text else [],
            }
            encrypted = native.get("reasoningEncryptedContent")
            if encrypted:
                item["encrypted_content"] = opaque_placeholder(encrypted, "enc")
            output.append(item)
        elif kind == "text":
            text = redact_text(scrub_credentials(scrub_paths(data.get("text") or "")))
            if text:
                output.append({"type": "message", "id": native.get("itemId") or "", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
        elif kind == "tool":
            state = _tool_state(data)
            output.append(
                {
                    "type": "function_call",
                    "id": native.get("itemId") or "",
                    "call_id": ids.map(data.get("id") or part["call_id"] or "", "call"),
                    "name": data.get("name") or "",
                    "arguments": json.dumps(_redact_value(state.get("input") or {}), ensure_ascii=False, separators=(",", ":")),
                }
            )
    tokens = entry["tokens"]
    cache = tokens.get("cache") or {}
    return {
        "id": entry["native"].get("responseId"),
        "object": "response",
        "model": entry.get("model"),
        "status": entry.get("finish") or "completed",
        "output": output,
        "usage": {
            "input_tokens": int(tokens.get("input") or 0),
            "output_tokens": int(tokens.get("output") or 0),
            "total_tokens": int(tokens.get("input") or 0) + int(tokens.get("output") or 0),
            "output_tokens_details": {"reasoning_tokens": int(tokens.get("reasoning") or 0)},
            "input_tokens_details": {"cached_tokens": int(cache.get("read") or 0)},
            # The Responses API has no cache-write counter; leaving it out keeps
            # both sides at "unknown" instead of claiming a measured zero.
        },
    }


def request_payload(history: list[dict], model: str) -> dict:
    """Rebuild the Responses-API request the harness would have sent."""
    items: list[dict] = []
    for message in history:
        if message["role"] == "user":
            items.append({"role": "user", "content": message["content"]})
            continue
        pending: list[dict] = []
        for block in message["content"]:
            kind = block["type"]
            if kind == "thinking":
                items.extend(pending)
                pending = []
                item: dict = {"type": "reasoning", "summary": [{"type": "summary_text", "text": block["thinking"]}]}
                if block.get("signature"):
                    item["encrypted_content"] = block["signature"]
                items.append(item)
            elif kind == "tool_call":
                items.extend(pending)
                pending = []
                items.append(
                    {
                        "type": "function_call",
                        "call_id": block["id"],
                        "name": block["name"],
                        "arguments": json.dumps(block["arguments"], ensure_ascii=False, separators=(",", ":")),
                    }
                )
            else:
                pending.append({"type": "output_text" if message["role"] == "assistant" else "input_text", "text": block.get("text", "")})
        if pending:
            items.append({"role": message["role"], "content": pending})
    return {"model": model, "input": items}


def _score(timeline: list[dict]) -> int:
    assistants = [entry for entry in timeline if entry["kind"] == "assistant"]
    tools = sum(1 for entry in assistants for part in entry["parts"] if part["type"] == "tool")
    parallel = sum(1 for entry in assistants if sum(1 for part in entry["parts"] if part["type"] == "tool") > 1)
    thinking = sum(1 for entry in assistants for part in entry["parts"] if part["type"] == "reasoning")
    cached = sum(1 for entry in assistants if (entry["tokens"].get("cache") or {}).get("read"))
    return parallel * 10 + thinking * 3 + min(tools, 8) + cached * 2


def best_window(timeline: list[dict], length: int) -> tuple[int, int]:
    best, best_start, best_len = -1, 0, 0
    for start in range(len(timeline)):
        if timeline[start]["kind"] != "user":
            continue
        end = min(start + length, len(timeline))
        if timeline[end - 1]["kind"] != "assistant":
            continue
        score = _score(timeline[start:end])
        if score > best:
            best, best_start, best_len = score, start, end - start
    if best < 0:
        raise SystemExit("no window with a user turn followed by an assistant turn")
    return best_start, best_len


def build(db_path: Path, session_id: str | None, corpus_id: str, turns_wanted: int) -> dict:
    db = open_db(db_path)
    try:
        session = pick_session(db, session_id)
        timeline = load_timeline(db, session["id"])
    finally:
        db.close()
    if not timeline:
        raise SystemExit("empty timeline for " + session["id"])

    start, length = best_window(timeline, turns_wanted)
    window = timeline[start : start + length]
    ids = IdMap("oc")
    files: dict[str, object] = {}
    turn_entries: list[dict] = []
    capabilities = {"multi_turn", "tool_results", "usage_totals"}
    mismatches: list[str] = []

    for index, entry in enumerate(window):
        if entry["kind"] != "assistant":
            continue
        history = [session_message(item, ids) for item in window[: index + 1]]
        request = {"model": entry.get("model") or session["model"].get("id"), "messages": history}
        expected = {
            "request": reference.canonical_request(
                "openai_responses", reference.responses_request(request)
            ),
            "response": session_response(entry, ids),
        }
        payload = provider_payload(entry, ids)
        rebuilt = reference.normalize_response("openai_responses", payload)
        for key in ("content", "finishReason", "usage", "id", "model"):
            if rebuilt.get(key) != expected["response"].get(key):
                mismatches.append(f"turn {index} {key}: session={expected['response'].get(key)!r} rebuilt={rebuilt.get(key)!r}")
        name = f"turns/{index:04d}"
        files[f"{name}.lmp.json"] = request
        files[f"{name}.request.json"] = expected["request"]
        files[f"{name}.response.json"] = payload
        files[f"{name}.expected.json"] = expected
        turn_entries.append({"index": index, "request": f"{name}.request.json", "response": f"{name}.response.json"})

        tools_used = sum(1 for part in entry["parts"] if part["type"] == "tool")
        if tools_used > 1:
            capabilities.add("parallel_tool_calls")
        if any(part["type"] == "reasoning" and (part["data"].get("native") or {}).get("reasoningEncryptedContent") for part in entry["parts"]):
            capabilities.add("opaque_state_roundtrip")
        if any(part["type"] == "reasoning" for part in entry["parts"]):
            capabilities.add("reasoning")
        tokens = entry["tokens"]
        if (tokens.get("cache") or {}).get("read"):
            capabilities.add("prompt_cache_usage")
        if int(tokens.get("input") or 0) > 24000:
            capabilities.add("long_context")
        # Capability claims are read off the redacted corpus, never off the raw
        # harness record: redaction replaces free text with ASCII filler, so a
        # corpus that only had multibyte text before redaction must not claim it.
        if any(ord(c) > 127 for c in json.dumps(payload, ensure_ascii=False)):
            capabilities.add("unicode_multibyte")

    if mismatches:
        shortened = [line if len(line) <= 400 else line[:400] + "…" for line in mismatches]
        raise SystemExit("harness record and rebuilt payload disagree:\n  " + "\n  ".join(shortened))

    meta = {
        "protocol": "openai_responses",
        "evidenceClass": "session_replay",
        "source": {
            "kind": "harness_session_store",
            "harness": "opencode",
            "harnessVersion": session["version"],
            "collectedAt": utc_now(),
            "redaction": "text_ids_and_opaque",
            "originPath": "$HOME/.local/share/opencode/opencode.db#" + session["id"],
        },
        "completeness": {
            "request": "reconstructed",
            "response": "normalized",
            "stream": "absent",
            "notes": (
                "OpenCode stores normalized session records, not provider HTTP bodies. The provider-shaped "
                "payloads in response.json are rebuilt field by field from those records and are NOT original "
                "wire traffic; they exist only to drive a Native Provider. Reasoning summaries, response "
                "metadata and transport headers were never persisted and are absent. Free text is neutral "
                "filler and encrypted reasoning state is replaced by same-length placeholders."
            ),
        },
        "capabilities": sorted(capabilities),
        "framing": "none",
        "stream": False,
        "turnCount": len(turn_entries),
        "files": {"turns": turn_entries, "expectations": "expectations.json"},
    }
    files["expectations.json"] = {
        "schemaVersion": "1.0",
        "corpus": corpus_id,
        "protocol": "openai_responses",
        "turns": [{"index": entry["index"], "request": entry["request"], "response": entry["response"]} for entry in turn_entries],
        "capabilities": sorted(capabilities),
    }
    return write_corpus(corpus_id, meta, files)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path(os.path.expanduser(DEFAULT_DB)))
    parser.add_argument("--session")
    parser.add_argument("--id", default="openai-opencode-session")
    parser.add_argument("--turns", type=int, default=10)
    args = parser.parse_args()
    if not args.db.exists():
        raise SystemExit(f"no OpenCode database at {args.db}")
    entry = build(args.db, args.session, args.id, args.turns)
    index_path = Path(__file__).resolve().parents[1] / "index.json"
    existing = json.loads(index_path.read_text())["entries"] if index_path.exists() else []
    write_index([item for item in existing if item["id"] != entry["id"]] + [entry])
    print(json.dumps({"id": entry["id"], "turns": entry["turnCount"], "capabilities": entry["capabilities"]}, indent=1))


if __name__ == "__main__":
    main()