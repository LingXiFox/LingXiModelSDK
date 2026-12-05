"""Import real Anthropic Messages traffic captured by Claude Code.

Claude Code persists, next to its normalized session, the provider's own
response objects (`assistant` records) and the message payloads it sent
(`api-request-blob`). We keep the captured response verbatim in structure,
replace free text with neutral filler, doctored every opaque signature, and
derive the request side from the same captured message payloads. Because the
request is reassembled rather than served from a raw HTTP body, the request
side is marked `reconstructed` and the corpus never claims byte-exact request
capture.

Run locally:  python3 conformance/replay/importers/import_claude_code.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reference  # noqa: E402
from common import write_corpus, write_index, utc_now  # noqa: E402
from redact import IdMap, opaque_placeholder, redact_text, scrub_credentials, scrub_paths  # noqa: E402


def _home_relative(path: Path) -> str:
    home = Path(os.path.expanduser("~"))
    try:
        return "$HOME/" + path.resolve().relative_to(home).as_posix()
    except ValueError:
        return "<local>/" + path.name


def load_records(session: Path) -> list[dict]:
    return [json.loads(line) for line in session.read_text(encoding="utf-8").splitlines() if line.strip()]


def merge_responses(records: list[dict]) -> list[dict]:
    """Claude Code splits one API response across one `assistant` record per content block."""
    merged: list[dict] = []
    for record in records:
        if record.get("type") != "assistant":
            continue
        message = record["message"]
        if merged and merged[-1]["requestId"] == record.get("requestId"):
            merged[-1]["message"]["content"].extend(message["content"])
            continue
        merged.append(
            {
                "requestId": record.get("requestId"),
                "record": record,
                "message": {
                    "id": message.get("id"),
                    "type": message.get("type", "message"),
                    "role": message.get("role", "assistant"),
                    "model": message.get("model"),
                    "content": list(message["content"]),
                    "stop_reason": message.get("stop_reason"),
                    "stop_sequence": message.get("stop_sequence"),
                    "usage": message.get("usage") or {},
                },
            }
        )
    return merged


def timeline(records: list[dict]) -> list[dict]:
    """Ordered user/assistant turns as the API saw them.

    Claude Code writes one record per tool_result, so a single user turn can
    arrive as several adjacent records. They are merged here: replaying them
    as separate messages would invent consecutive user turns the wire never
    had, and the LMP adapters would fold them into one request anyway.
    """
    responses = merge_responses(records)
    turns: list[dict] = []
    consumed: set[int] = set()
    for record in records:
        kind = record.get("type")
        if kind == "assistant":
            for resp in responses:
                if resp["record"] is record and id(resp) not in consumed:
                    consumed.add(id(resp))
                    turns.append({"role": "assistant", "message": resp["message"], "requestId": resp["requestId"]})
                    break
        elif kind == "user":
            message = record.get("message") or {}
            content = message.get("content")
            if isinstance(content, str):
                if content.strip():
                    turns.append({"role": "user", "message": {"role": "user", "content": [{"type": "text", "text": content}]}})
            elif isinstance(content, list) and content:
                blocks = [block for block in content if block.get("type") in {"tool_result", "text"}]
                if blocks:
                    _append_user(turns, blocks)
    return turns


def _append_user(turns: list[dict], blocks: list[dict]) -> None:
    if turns and turns[-1]["role"] == "user":
        turns[-1]["message"]["content"].extend(blocks)
    else:
        turns.append({"role": "user", "message": {"role": "user", "content": list(blocks)}})


def score_window(turns: list[dict], start: int, length: int) -> int:
    window = turns[start : start + length]
    assistants = [t for t in window if t["role"] == "assistant"]
    tools = sum(1 for a in assistants for b in a["message"]["content"] if b.get("type") == "tool_use")
    parallel = sum(1 for a in assistants if sum(1 for b in a["message"]["content"] if b.get("type") == "tool_use") > 1)
    thinking = sum(1 for a in assistants for b in a["message"]["content"] if b.get("type") == "thinking")
    unicode = sum(
        1
        for a in assistants
        for b in a["message"]["content"]
        if b.get("type") == "text" and any(ord(c) > 127 for c in b.get("text", ""))
    )
    return parallel * 10 + thinking * 3 + min(tools, 6) + unicode * 4


def _has_prompt(turn: dict) -> bool:
    return any(block.get("type") == "text" and (block.get("text") or "").strip() for block in turn["message"]["content"])


def best_window(turns: list[dict], length: int) -> tuple[int, int]:
    """Pick a contiguous slice that starts on a real user prompt.

    Starting anywhere else would put orphan tool_result blocks at the head of
    the history, whose originating tool_use never appears: a request the
    provider would reject, and a silently broken replay context.
    """
    best, best_start, best_len = -1, 0, length
    for start in range(len(turns)):
        if turns[start]["role"] != "user" or not _has_prompt(turns[start]):
            continue
        end = min(start + length, len(turns))
        if turns[end - 1]["role"] != "assistant":
            continue
        score = score_window(turns, start, end - start)
        if score > best:
            best, best_start, best_len = score, start, end - start
    if best < 0:
        raise SystemExit("no window with a user prompt followed by an assistant turn")
    return best_start, best_len


def lmp_from_history(window: list[dict], tools: dict[str, dict], model: str | None, ids: IdMap) -> dict:
    """Convert the captured turns into an LMP request for the final assistant turn."""
    messages: list[dict] = []
    for turn in window[:-1]:
        blocks: list[dict] = []
        for block in turn["message"]["content"]:
            kind = block.get("type")
            if kind == "text":
                text = redact_text(scrub_paths(scrub_credentials(block.get("text") or "")))
                if text:
                    blocks.append({"type": "text", "text": text})
            elif kind == "thinking":
                entry = {"type": "thinking", "thinking": redact_text(block.get("thinking") or "")}
                if block.get("signature"):
                    entry["signature"] = opaque_placeholder(block["signature"], "sig")
                blocks.append(entry)
            elif kind == "tool_use":
                blocks.append(
                    {
                        "type": "tool_call",
                        "id": ids.map(block["id"], "call"),
                        "name": block["name"],
                        "arguments": _redact_value(block.get("input") or {}, ids),
                    }
                )
            elif kind == "tool_result":
                blocks.append(
                    {
                        "type": "tool_result",
                        "toolCallId": ids.map(block.get("tool_use_id") or "", "call"),
                        "content": _tool_result_text(block),
                    }
                )
        if blocks:
            messages.append({"role": "assistant" if turn["role"] == "assistant" else "user", "content": blocks})

    definitions = []
    for call in _tool_calls(window):
        name = call["name"]
        if name in tools:
            definitions.append(
                {
                    "name": name,
                    "description": redact_text(scrub_credentials(tools[name].get("description") or ""))[:400],
                    "parameters": tools[name].get("input_schema") or {"type": "object", "properties": {}},
                }
            )
            tools.pop(name)
    request: dict = {"model": model, "messages": messages, "tools": definitions}
    usage = window[-1]["message"]["usage"]
    request["maxTokens"] = min(int(usage.get("output_tokens") or 1024) * 4, 32000)
    return request


def _tool_calls(window: list[dict]) -> list[dict]:
    return [b for t in window for b in t["message"]["content"] if b.get("type") == "tool_use"]


def _tool_result_text(block: dict) -> str:
    content = block.get("content")
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text") or "")
    joined = "\n".join(parts)
    return redact_text(scrub_credentials(scrub_paths(joined)))


def _redact_value(value, ids: IdMap):
    if isinstance(value, str):
        return redact_text(scrub_credentials(scrub_paths(value)))
    if isinstance(value, list):
        return [_redact_value(item, ids) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item, ids) for key, item in value.items()}
    return value


def redact_response(message: dict) -> tuple[dict, int]:
    """Keep the provider's response shape; replace free text and opaque state."""
    doctored = 0
    content = []
    for block in message["content"]:
        kind = block.get("type")
        if kind == "text":
            content.append({"type": "text", "text": redact_text(scrub_credentials(scrub_paths(block.get("text") or "")))})
        elif kind == "thinking":
            entry = {"type": "thinking", "thinking": redact_text(block.get("thinking") or "")}
            if block.get("signature"):
                entry["signature"] = opaque_placeholder(block["signature"], "sig")
                doctored += 1
            content.append(entry)
        elif kind == "tool_use":
            content.append(
                {
                    "type": "tool_use",
                    "id": block["id"],
                    "name": block["name"],
                    "input": _redact_value(block.get("input") or {}, IdMap("r")),
                }
            )
        elif kind == "tool_result":
            content.append({**block, "content": _tool_result_text(block)})
        else:
            content.append(block)
    redacted = {
        "id": message.get("id"),
        "type": message.get("type", "message"),
        "role": message.get("role", "assistant"),
        "model": message.get("model"),
        "content": content,
        "stop_reason": message.get("stop_reason"),
        "usage": _redact_usage(message.get("usage") or {}),
    }
    return redacted, doctored


def _redact_usage(usage: dict) -> dict:
    """Usage carries no personal data; keep the numeric fields a normalizer reads."""
    keep = {
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    }
    out = {key: usage[key] for key in keep if key in usage}
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("thinking_tokens"), int):
        out["output_tokens_details"] = {"thinking_tokens": details["thinking_tokens"]}
    return out


def tools_by_name(records: list[dict]) -> dict[str, dict]:
    for record in records:
        if record.get("type") == "api-request-shape":
            return {tool["name"]: tool for tool in (record.get("shape") or {}).get("tools") or [] if "name" in tool}
    return {}


def build(session: Path, corpus_id: str, turns_wanted: int) -> dict:
    records = load_records(session)
    turns = timeline(records)
    if not turns:
        raise SystemExit("no turns found in " + str(session))
    start, length = best_window(turns, turns_wanted)
    window = turns[start : start + length]

    ids = IdMap("cc")
    tools = tools_by_name(records)
    model = window[-1]["message"].get("model")
    files: dict[str, object] = {}
    turn_entries = []
    doctored_total = 0
    capabilities = {"multi_turn", "tool_results", "usage_totals"}

    for index, turn in enumerate(window):
        if turn["role"] != "assistant":
            continue
        redacted_response, doctored = redact_response(turn["message"])
        doctored_total += doctored
        history = window[: index + 1]
        request = lmp_from_history(history, dict(tools), model, ids)
        expected_request = reference.canonical_request(
            "anthropic_messages", reference.anthropic_request(request)
        )
        expected_response = reference.normalize_response("anthropic_messages", redacted_response)
        name = f"turns/{index:04d}"
        files[f"{name}.lmp.json"] = request
        files[f"{name}.request.json"] = expected_request
        files[f"{name}.response.json"] = redacted_response
        files[f"{name}.expected.json"] = {"request": expected_request, "response": expected_response}
        turn_entries.append(
            {
                "index": index,
                "request": f"{name}.request.json",
                "response": f"{name}.response.json",
            }
        )
        tools_used = sum(1 for b in redacted_response["content"] if b.get("type") == "tool_use")
        if tools_used > 1:
            capabilities.add("parallel_tool_calls")
        if any(b.get("type") == "thinking" for b in redacted_response["content"]):
            capabilities.add("reasoning")
        if doctored:
            capabilities.add("opaque_state_roundtrip")
        if any(
            b.get("type") == "text" and any(ord(c) > 127 for c in b.get("text", ""))
            for b in redacted_response["content"]
        ):
            capabilities.add("unicode_multibyte")
        usage = redacted_response["usage"]
        if usage.get("cache_read_input_tokens") is not None:
            capabilities.add("prompt_cache_usage")
        if usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) > 30000:
            capabilities.add("long_context")

    meta = {
        "protocol": "anthropic_messages",
        "evidenceClass": "wire_replay",
        "source": {
            "kind": "local_harness_capture",
            "harness": "claude-code",
            "harnessVersion": next((r.get("version") for r in records if r.get("version")), "unknown"),
            "collectedAt": next((r.get("timestamp") for r in records if r.get("timestamp")), utc_now()),
            "redaction": "text_ids_and_opaque",
            "originPath": _home_relative(session),
        },
        "completeness": {
            "request": "reconstructed",
            "response": "exact",
            "stream": "absent",
            "notes": (
                "Response objects are the provider payloads Claude Code stored verbatim in its session "
                "records. HTTP headers and raw bytes were not retained, so transport framing is out of "
                "scope. The request side is reassembled from the captured message payloads, and every "
                f"free-text field is neutral filler. {doctored_total} thinking signatures were replaced "
                "with same-length placeholders, so signature preservation is asserted as shape and "
                "roundtrip only, never as wire authenticity."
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
        "protocol": "anthropic_messages",
        "turns": [
            {"index": entry["index"], "request": entry["request"], "response": entry["response"]}
            for entry in turn_entries
        ],
        "capabilities": sorted(capabilities),
    }
    return write_corpus(corpus_id, meta, files)


def default_session() -> Path | None:
    root = Path(os.path.expanduser("~")) / ".claude" / "projects"
    if not root.is_dir():
        return None
    candidates = sorted(root.glob("*/*.jsonl"), key=lambda p: p.stat().st_size, reverse=True)
    return candidates[0] if candidates else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path)
    parser.add_argument("--id", default="anthropic-claude-code-wire")
    parser.add_argument("--turns", type=int, default=6)
    args = parser.parse_args()
    session = args.session or default_session()
    if session is None:
        raise SystemExit("no Claude Code session found; pass --session")
    entry = build(session, args.id, args.turns)
    index_path = Path(__file__).resolve().parents[1] / "index.json"
    existing = json.loads(index_path.read_text())["entries"] if index_path.exists() else []
    write_index([item for item in existing if item["id"] != entry["id"]] + [entry])
    print(json.dumps({"id": entry["id"], "turns": entry["turnCount"], "capabilities": entry["capabilities"]}, indent=1))


if __name__ == "__main__":
    main()