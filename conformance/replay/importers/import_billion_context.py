"""Import billion-context relay sessions as Session Replay corpora.

The relay stores, per session, the conversation it forwarded: the protocol it
spoke, the upstream origin, the wire order of every block, real tool-call ids,
reasoning content and token accounting. It does not store the upstream HTTP
body, so this is Session Replay and every corpus built here is marked
``completeness.response = "normalized"``.

Two properties of the source are recorded rather than papered over:

* the relay folds or blocks some messages, and says which in
  ``state.messageRefs.byRaw``; blocked messages are never used;
* arguments arrive as JSON text, so they are parsed and re-serialized exactly
  the way the protocol requires.

Run locally:  python3 conformance/replay/importers/import_billion_context.py
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reference  # noqa: E402
from common import write_corpus, write_index, utc_now  # noqa: E402
from redact import IdMap, redact_text, scrub_credentials, scrub_paths  # noqa: E402

SESSIONS = "~/.local/share/billion-context/sessions"

PROTOCOLS = {
    "openai": "openai_chat_completions",
    "responses": "openai_responses",
    "anthropic": "anthropic_messages",
}


def _clean(text: str) -> str:
    return redact_text(scrub_credentials(scrub_paths(text)))


def _arguments(raw) -> dict:
    if isinstance(raw, dict):
        return {key: _clean_value(value) for key, value in raw.items()}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {"raw": _clean(raw)}
        if isinstance(parsed, dict):
            return {key: _clean_value(value) for key, value in parsed.items()}
        return {"raw": _clean(raw)}
    return {}


def _clean_value(value):
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        return [_clean_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean_value(item) for key, item in value.items()}
    return value


def load_session(path: Path) -> tuple[dict, list[dict]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    payload = document.get("payload") or document
    blocked = set()
    for raw_id, target in ((payload.get("state") or {}).get("messageRefs") or {}).get("byRaw", {}).items():
        if target == "BLOCKED":
            blocked.add(raw_id)
    messages = [item for item in (payload.get("messages") or []) if item.get("id") not in blocked]
    return payload, messages


def timeline(messages: list[dict], ids: IdMap) -> list[dict]:
    """Group the relay's per-block records into LMP turns by wire order."""
    ordered = sorted(messages, key=lambda item: (item.get("wireIndex") or 0))
    turns: list[dict] = []
    for message in ordered:
        role = message.get("role")
        kind = message.get("contentType")
        text = message.get("text") or ""
        if role == "user":
            turns.append({"role": "user", "blocks": [{"type": "text", "text": _clean(text)}]})
        elif role == "tool" and kind == "tool-result":
            turns.append(
                {
                    "role": "tool",
                    "blocks": [
                        {
                            "type": "tool_result",
                            "toolCallId": ids.map(message.get("toolCallId") or "", "call"),
                            "content": _clean(text),
                        }
                    ],
                }
            )
        elif role == "assistant":
            block: dict | None = None
            if kind == "reasoning":
                block = {"type": "thinking", "thinking": _clean(message.get("reasoningContent") or text)}
            elif kind == "text":
                block = {"type": "text", "text": _clean(text)}
            elif kind == "tool-call":
                block = {
                    "type": "tool_call",
                    "id": ids.map(message.get("toolCallId") or "", "call"),
                    "name": message.get("toolName") or "",
                    "arguments": _arguments(text),
                }
            if block is None:
                continue
            if turns and turns[-1]["role"] == "assistant":
                turns[-1]["blocks"].append(block)
            else:
                turns.append({"role": "assistant", "blocks": [block]})
    return turns


def _usage(stats: dict) -> dict:
    input_tokens = int(stats.get("inputTokens") or 0)
    output_tokens = int(stats.get("outputTokens") or 0)
    cached = int(stats.get("cachedTokens") or 0)
    return {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": input_tokens + output_tokens,
        "reasoningTokens": None,
        "cacheReadTokens": cached or None,
        "cacheWriteTokens": None,
    }


def session_response(turn: dict, usage: dict, model: str) -> dict:
    return {
        # The relay records no completion id, but it does record the model.
        "id": None,
        "model": model,
        "content": list(turn["blocks"]),
        # The relay records the wire order and blocks, not a finish reason.
        "finishReason": None,
        "usage": usage,
    }


def chat_payload(turn: dict, usage: dict, model: str) -> dict:
    reasoning = "".join(b["thinking"] for b in turn["blocks"] if b["type"] == "thinking")
    text = "".join(b["text"] for b in turn["blocks"] if b["type"] == "text")
    calls = [
        {
            "id": b["id"],
            "type": "function",
            "function": {"name": b["name"], "arguments": json.dumps(b["arguments"], ensure_ascii=False, separators=(",", ":"))},
        }
        for b in turn["blocks"]
        if b["type"] == "tool_call"
    ]
    message: dict = {"role": "assistant", "content": text}
    if reasoning:
        message["reasoning_content"] = reasoning
    if calls:
        message["tool_calls"] = calls
    return {
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": message}],
        "usage": {
            "prompt_tokens": usage["inputTokens"],
            "completion_tokens": usage["outputTokens"],
            "total_tokens": usage["totalTokens"],
            **(
                {"prompt_tokens_details": {"cached_tokens": usage["cacheReadTokens"]}}
                if usage["cacheReadTokens"]
                else {}
            ),
        },
    }


def _score(window: list[dict]) -> int:
    score = 0
    for turn in window:
        if turn["role"] != "assistant":
            continue
        calls = sum(1 for b in turn["blocks"] if b["type"] == "tool_call")
        if calls > 1:
            score += 12
        if any(b["type"] == "thinking" for b in turn["blocks"]):
            score += 4
        if any(b["type"] == "tool_call" for b in turn["blocks"]):
            score += 2
    return score


def best_window(turns: list[dict], length: int) -> tuple[int, int]:
    """Pick the richest window that starts on a user turn and ends on a model turn."""
    best, best_start, best_len = -1, 0, 0
    for start in range(len(turns)):
        if turns[start]["role"] != "user":
            continue
        for end in range(start + 2, min(start + length, len(turns)) + 1):
            if turns[end - 1]["role"] != "assistant":
                continue
            score = _score(turns[start:end]) + (end - start)
            if score > best:
                best, best_start, best_len = score, start, end - start
    if best < 0:
        raise SystemExit("no window with a user turn followed by an assistant turn")
    return best_start, best_len


def build(path: Path, corpus_id: str, turns_wanted: int) -> dict:
    payload, messages = load_session(path)
    meta = payload.get("meta") or {}
    protocol = PROTOCOLS.get(meta.get("protocol") or "")
    if protocol != "openai_chat_completions":
        raise SystemExit(f"{path.name}: protocol {meta.get('protocol')!r} is not chat completions")
    model = ((payload.get("metadata") or {}).get("lastModel")) or "unknown"
    stats = payload.get("stats") or {}
    usage = _usage(stats)

    ids = IdMap("bc")
    turns = timeline(messages, ids)
    if not turns:
        raise SystemExit("no usable turns in " + str(path))
    start, length = best_window(turns, turns_wanted)
    window = turns[start : start + length]

    files: dict[str, object] = {}
    entries: list[dict] = []
    capabilities = {"multi_turn", "tool_results", "usage_totals"}
    mismatches: list[str] = []

    for index, turn in enumerate(window):
        if turn["role"] != "assistant":
            continue
        history = [{"role": item["role"], "content": list(item["blocks"])} for item in window[: index + 1]]
        request = {"model": model, "messages": history}
        expected_response = session_response(turn, usage, model)
        provider_payload = chat_payload(turn, usage, model)
        rebuilt = reference.normalize_response(protocol, provider_payload)
        for key in ("content", "usage", "id", "model", "finishReason"):
            if rebuilt.get(key) != expected_response.get(key):
                mismatches.append(f"turn {index} {key}")
        name = f"turns/{index:04d}"
        files[f"{name}.lmp.json"] = request
        files[f"{name}.request.json"] = reference.canonical_request(protocol, reference.chat_request(request))
        files[f"{name}.response.json"] = provider_payload
        files[f"{name}.expected.json"] = {
            "request": files[f"{name}.request.json"],
            "response": expected_response,
        }
        entries.append({"index": index, "request": f"{name}.request.json", "response": f"{name}.response.json"})

        calls = sum(1 for b in turn["blocks"] if b["type"] == "tool_call")
        if calls > 1:
            capabilities.add("parallel_tool_calls")
        if any(b["type"] == "thinking" for b in turn["blocks"]):
            capabilities.add("reasoning")
        if usage["cacheReadTokens"]:
            capabilities.add("prompt_cache_usage")
        if usage["inputTokens"] > 24000:
            capabilities.add("long_context")

    if mismatches:
        raise SystemExit("harness record and rebuilt payload disagree: " + ", ".join(mismatches[:10]))

    corpus_meta = {
        "protocol": protocol,
        "evidenceClass": "session_replay",
        "source": {
            "kind": "harness_session_store",
            "harness": "billion-context-relay",
            "collectedAt": utc_now(),
            "redaction": "text_ids_and_opaque",
            "originPath": "$HOME/.local/share/billion-context/sessions/openai/" + path.name,
        },
        "completeness": {
            "request": "reconstructed",
            "response": "normalized",
            "stream": "absent",
            "notes": (
                "The relay stores the conversation it forwarded: protocol, upstream origin, wire order "
                "of every block, real tool-call ids, reasoning content and token accounting. It does not "
                "store the upstream HTTP body, so response.json is rebuilt field by field and is NOT wire "
                "traffic. No finish reason is recorded, so it is left unasserted. Messages the relay "
                "marked as blocked are excluded. Tool arguments arrive as JSON text and are re-serialized "
                "the way the protocol requires."
            ),
        },
        "capabilities": sorted(capabilities),
        "framing": "none",
        "stream": False,
        "turnCount": len(entries),
        "files": {"turns": entries, "expectations": "expectations.json"},
    }
    files["expectations.json"] = {
        "schemaVersion": "1.0",
        "corpus": corpus_id,
        "protocol": protocol,
        "turns": [{"index": e["index"], "request": e["request"], "response": e["response"]} for e in entries],
        "capabilities": sorted(capabilities),
    }
    return write_corpus(corpus_id, corpus_meta, files)


def default_session() -> Path:
    candidates = sorted(glob.glob(os.path.join(os.path.expanduser(SESSIONS), "openai", "*.json")))
    if not candidates:
        raise SystemExit("no billion-context chat sessions found")
    best, best_score = None, -1
    for candidate in candidates:
        try:
            _, messages = load_session(Path(candidate))
            turns = timeline(messages, IdMap("probe"))
            start, length = best_window(turns, 12)
        except SystemExit:
            continue
        score = _score(turns[start : start + length])
        if score > best_score:
            best, best_score = Path(candidate), score
    if best is None:
        raise SystemExit("no chat session has a usable window")
    return best


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", type=Path, default=None)
    parser.add_argument("--id", default="openai-chat-relay-session")
    parser.add_argument("--turns", type=int, default=12)
    args = parser.parse_args()
    path = args.session or default_session()
    entry = build(path, args.id, args.turns)
    index_path = Path(__file__).resolve().parents[1] / "index.json"
    existing = json.loads(index_path.read_text())["entries"] if index_path.exists() else []
    write_index([item for item in existing if item["id"] != entry["id"]] + [entry])
    print(json.dumps({"id": entry["id"], "turns": entry["turnCount"], "capabilities": entry["capabilities"]}, indent=1))


if __name__ == "__main__":
    main()