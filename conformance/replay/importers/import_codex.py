"""Import Codex rollout logs as Session Replay corpora.

Codex persists, per turn, the Responses-API *items* the model produced
(reasoning with real encrypted state, function calls with their call ids,
outputs) plus the provider response id and token accounting. It does not
persist the HTTP envelope: no headers, no raw bytes, no `object`/`status`.

So this corpus is Session Replay. Each turn is marked
`completeness.response = "normalized"`.

One coverage gap is recorded rather than papered over: Codex leans on
`custom_tool_call` (freeform string input) for its exec/js tools, and the
Responses adapter in this repo maps only `function_call`. Those items are
excluded from the corpus and the gap is written into the corpus notes.

Run locally:  python3 conformance/replay/importers/import_codex.py
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path

import compression.zstd as zstd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reference  # noqa: E402
from common import write_corpus, write_index, utc_now  # noqa: E402
from redact import IdMap, opaque_placeholder, redact_text, scrub_credentials, scrub_paths  # noqa: E402

SESSIONS = "~/.codex/sessions"

# Assistant-side item types. Everything else in a turn is input the client sent.
ASSISTANT_ITEMS = {"reasoning", "function_call", "custom_tool_call", "message"}


def _text_of(blocks) -> str:
    out = []
    for block in blocks or []:
        if isinstance(block, dict) and block.get("type") == "input_text":
            out.append(block.get("text") or "")
        elif isinstance(block, dict) and block.get("type") == "output_text":
            out.append(block.get("text") or "")
        elif isinstance(block, str):
            out.append(block)
    return "\n".join(out)


def read_rollout(path: Path) -> tuple[dict, list[dict], int]:
    """Return (session_meta, turns, skipped_custom_calls)."""
    meta: dict = {}
    pending: list[dict] = []
    turns: list[dict] = []
    skipped = 0
    model = None
    with zstd.open(path, "rb") as stream:
        for line in stream:
            if not line.strip():
                continue
            record = json.loads(line)
            kind = record.get("type")
            payload = record.get("payload") or {}
            if kind == "session_meta":
                meta = {
                    "cli_version": payload.get("cli_version"),
                    "model_provider": payload.get("model_provider"),
                    "session_id": payload.get("session_id"),
                }
            elif kind == "turn_context":
                model = payload.get("model") or model
            elif kind == "response_item":
                pending.append(payload)
            elif kind == "token_usage_record":
                assistant = [item for item in pending if item.get("type") in ASSISTANT_ITEMS and not (item.get("type") == "message" and item.get("role") != "assistant")]
                inputs = [item for item in pending if item not in assistant]
                skipped += sum(1 for item in assistant if item.get("type") == "custom_tool_call")
                kept = [item for item in assistant if item.get("type") != "custom_tool_call"]
                if kept and (inputs or turns):
                    turns.append(
                        {
                            "inputs": inputs,
                            "items": kept,
                            "usage": payload.get("usage") or {},
                            "responseId": payload.get("response_id"),
                            "model": model,
                        }
                    )
                pending = []
    return meta, turns, skipped


def item_to_block(item: dict, ids: IdMap) -> dict | None:
    kind = item.get("type")
    if kind == "reasoning":
        summary = "\n".join(block.get("text") or "" for block in item.get("summary") or [] if isinstance(block, dict))
        block: dict = {"type": "thinking", "thinking": redact_text(summary)}
        encrypted = item.get("encrypted_content")
        if encrypted:
            block["signature"] = opaque_placeholder(encrypted, "enc")
        return block
    if kind == "message" and item.get("role") == "assistant":
        text = redact_text(scrub_credentials(scrub_paths(_text_of(item.get("content")))))
        return {"type": "text", "text": text} if text else None
    if kind == "function_call":
        try:
            arguments = json.loads(item.get("arguments") or "{}")
        except ValueError:
            arguments = {"raw": item.get("arguments") or ""}
        arguments = redact_text_arguments(arguments)
        return {"type": "tool_call", "id": ids.map(item.get("call_id") or "", "call"), "name": item.get("name") or "", "arguments": arguments}
    return None


def redact_text_arguments(value):
    if isinstance(value, str):
        return redact_text(scrub_credentials(scrub_paths(value)))
    if isinstance(value, list):
        return [redact_text_arguments(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_text_arguments(item) for key, item in value.items()}
    return value


def input_to_message(items: list[dict], ids: IdMap, known_calls: set[str]) -> dict | None:
    blocks: list[dict] = []
    for item in items:
        kind = item.get("type")
        if kind == "message" and item.get("role") in ("user", "developer"):
            text = redact_text(scrub_credentials(scrub_paths(_text_of(item.get("content")))))
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            call_id = item.get("call_id") or ""
            # A tool result without its call would be a request the provider
            # rejects, so outputs of dropped items are dropped with them.
            if call_id not in known_calls:
                continue
            text = redact_text(scrub_credentials(scrub_paths(_text_of(item.get("output")))))
            blocks.append({"type": "tool_result", "toolCallId": ids.map(call_id, "call"), "content": text})
    return {"role": "user", "content": blocks} if blocks else None


def response_items(items: list[dict], ids: IdMap) -> list[dict]:
    """Provider-envelope items for this turn, rebuilt from what Codex stored."""
    out: list[dict] = []
    for item in items:
        kind = item.get("type")
        if kind == "reasoning":
            summary = "\n".join(block.get("text") or "" for block in item.get("summary") or [] if isinstance(block, dict))
            entry: dict = {
                "type": "reasoning",
                "id": item.get("id"),
                "summary": [{"type": "summary_text", "text": redact_text(summary)}] if summary else [],
            }
            if item.get("encrypted_content"):
                entry["encrypted_content"] = opaque_placeholder(item["encrypted_content"], "enc")
            out.append(entry)
        elif kind == "message":
            out.append({"type": "message", "id": item.get("id"), "role": "assistant", "content": [{"type": "output_text", "text": redact_text(scrub_credentials(scrub_paths(_text_of(item.get("content")))))}]})
        elif kind == "function_call":
            out.append(
                {
                    "type": "function_call",
                    "id": item.get("id"),
                    "call_id": ids.map(item.get("call_id") or "", "call"),
                    "name": item.get("name") or "",
                    "arguments": json.dumps(redact_text_arguments(json.loads(item.get("arguments") or "{}")), ensure_ascii=False, separators=(",", ":")),
                }
            )
    return out


def request_items(history: list[dict]) -> list[dict]:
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
                items.append({"type": "function_call", "call_id": block["id"], "name": block["name"], "arguments": json.dumps(block["arguments"], ensure_ascii=False, separators=(",", ":"))})
            else:
                pending.append({"type": "output_text", "text": block.get("text", "")})
        if pending:
            items.append({"role": "assistant", "content": pending})
    return items


def build(path: Path, corpus_id: str, turns_wanted: int) -> dict:
    meta, turns, skipped = read_rollout(path)
    if not turns:
        raise SystemExit("no usable turns in " + str(path))
    # Slice a contiguous window that holds the richest turn at its end, so the
    # history leading to it is real rather than a synthetic replay start.
    best = max(range(len(turns)), key=lambda index: len(turns[index]["items"]) * 10 + (2 if any(i.get("type") == "reasoning" for i in turns[index]["items"]) else 0) + len(turns[index]["inputs"]))
    start = max(0, best - turns_wanted + 1)
    window = turns[start : best + 1]

    ids = IdMap("cx")
    history: list[dict] = []
    files: dict[str, object] = {}
    entries: list[dict] = []
    capabilities = {"multi_turn", "tool_results", "usage_totals", "opaque_state_roundtrip"}
    known_calls = {
        item.get("call_id") or ""
        for turn in window
        for item in turn["items"]
        if item.get("type") in ("function_call", "custom_tool_call")
    }
    def append(message: dict) -> None:
        # A turn can end without a user message (tool outputs only, or
        # compaction), which would otherwise leave two assistant messages
        # adjacent. LMP groups content by role, so merge them.
        if history and history[-1]["role"] == message["role"]:
            history[-1] = {"role": message["role"], "content": history[-1]["content"] + message["content"]}
        else:
            history.append(message)

    for index, turn in enumerate(window):
        incoming = input_to_message(turn["inputs"], ids, known_calls)
        if incoming:
            append(incoming)
        assistant = {"role": "assistant", "content": [block for block in (item_to_block(item, ids) for item in turn["items"]) if block]}
        usage_raw = turn["usage"]
        expectation = {
            "id": turn["responseId"],
            "model": turn["model"],
            "content": assistant["content"],
            "finishReason": None,
            "usage": {
                "inputTokens": int(usage_raw.get("input_tokens") or 0),
                "outputTokens": int(usage_raw.get("output_tokens") or 0),
                "totalTokens": int(usage_raw.get("total_tokens") or 0),
                "reasoningTokens": int(usage_raw.get("reasoning_output_tokens") or 0),
                "cacheReadTokens": int(usage_raw.get("cached_input_tokens") or 0),
                # Codex records cache_write_input_tokens, but the Responses
                # envelope exposes no field for it, so it is not asserted here.
                "cacheWriteTokens": None,
            },
        }
        request = {"model": turn["model"], "messages": history + [assistant]}
        payload = {
            "id": turn["responseId"],
            "object": "response",
            "model": turn["model"],
            "output": response_items(turn["items"], ids),
            "usage": {
                "input_tokens": int(usage_raw.get("input_tokens") or 0),
                "output_tokens": int(usage_raw.get("output_tokens") or 0),
                "total_tokens": int(usage_raw.get("total_tokens") or 0),
                "output_tokens_details": {"reasoning_tokens": int(usage_raw.get("reasoning_output_tokens") or 0)},
                "input_tokens_details": {"cached_tokens": int(usage_raw.get("cached_input_tokens") or 0)},
            },
        }
        rebuilt = reference.normalize_response("openai_responses", payload)
        problems = [f"turn {index} {key}" for key in ("content", "usage", "id", "model") if rebuilt.get(key) != expectation.get(key)]
        if problems:
            raise SystemExit("harness record and rebuilt payload disagree: " + ", ".join(problems))

        name = f"turns/{index:04d}"
        canonical = reference.canonical_request(
            "openai_responses", reference.responses_request(request)
        )
        files[f"{name}.lmp.json"] = request
        files[f"{name}.request.json"] = canonical
        files[f"{name}.response.json"] = payload
        files[f"{name}.expected.json"] = {"request": canonical, "response": expectation}
        entries.append({"index": index, "request": f"{name}.request.json", "response": f"{name}.response.json"})
        append(assistant)

        if sum(1 for item in turn["items"] if item.get("type") == "function_call") > 1:
            capabilities.add("parallel_tool_calls")
        if any(item.get("type") == "reasoning" for item in turn["items"]):
            capabilities.add("reasoning")
        if int(usage_raw.get("cached_input_tokens") or 0):
            capabilities.add("prompt_cache_usage")
        if int(usage_raw.get("input_tokens") or 0) > 24000:
            capabilities.add("long_context")

    corpus_meta = {
        "protocol": "openai_responses",
        "evidenceClass": "session_replay",
        "source": {
            "kind": "harness_session_store",
            "harness": "codex",
            "harnessVersion": meta.get("cli_version"),
            "collectedAt": utc_now(),
            "redaction": "text_ids_and_opaque",
            "originPath": "$HOME/.codex/sessions/" + path.name,
        },
        "completeness": {
            "request": "reconstructed",
            "response": "normalized",
            "stream": "absent",
            "notes": (
                "Codex rollout logs store Responses-API items, the provider response id and per-response token "
                "counts, but not the HTTP envelope. response.json is rebuilt from those items and is NOT original "
                "wire traffic; `status`, `object` metadata and transport headers were never persisted, so "
                "finishReason is left unasserted. "
                f"{skipped} custom_tool_call items (freeform tool input) were dropped because the Responses adapter "
                "maps only function_call; that gap is documented rather than silently reshaped. Codex also records "
                "cache_write_input_tokens, which has no field in the Responses envelope, so it is not asserted."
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
        "protocol": "openai_responses",
        "turns": [{"index": entry["index"], "request": entry["request"], "response": entry["response"]} for entry in entries],
        "capabilities": sorted(capabilities),
    }
    return write_corpus(corpus_id, corpus_meta, files)


def default_rollout() -> Path:
    files = glob.glob(os.path.join(os.path.expanduser(SESSIONS), "**", "*.jsonl.zst"), recursive=True)
    if not files:
        raise SystemExit("no Codex rollouts found under " + SESSIONS)
    # Smallest rollouts that still carry model output keep the corpus compact.
    sized = [candidate for candidate in sorted(files, key=os.path.getsize) if 200_000 <= os.path.getsize(candidate) <= 40_000_000]
    # Codex leans on custom_tool_call (freeform input), which the Responses
    # adapter does not map. Preferring a rollout that uses function_call keeps
    # the corpus inside the covered surface instead of dropping every tool call.
    fallback = None
    for candidate in sized[:40]:
        functions = custom = 0
        try:
            with zstd.open(candidate, "rb") as stream:
                for line in stream:
                    if b'"function_call"' in line:
                        functions += 1
                    elif b'"custom_tool_call"' in line:
                        custom += 1
        except Exception:
            continue
        if functions >= 5 and functions > custom * 3:
            return Path(candidate)
        if fallback is None and functions >= 5:
            fallback = Path(candidate)
    return fallback or Path(sized[-1])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rollout", type=Path, default=None)
    parser.add_argument("--id", default="openai-codex-session")
    parser.add_argument("--turns", type=int, default=6)
    args = parser.parse_args()
    path = args.rollout or default_rollout()
    entry = build(path, args.id, args.turns)
    index_path = Path(__file__).resolve().parents[1] / "index.json"
    existing = json.loads(index_path.read_text())["entries"] if index_path.exists() else []
    write_index([item for item in existing if item["id"] != entry["id"]] + [entry])
    print(json.dumps({"id": entry["id"], "turns": entry["turnCount"], "capabilities": entry["capabilities"]}, indent=1))


if __name__ == "__main__":
    main()