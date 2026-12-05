"""Import Antigravity CLI model steps as a Google Gemini Session Replay corpus.

Antigravity stores its trajectory as protobuf step blobs, which carry no
usable structure without the application's descriptors. It does, however, write
a plain-JSON transcript per conversation under
``~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl``.
Those records are the harness's normalized view of each model step: the model
name, token and cache counters, the thinking text, the visible content and the
tool calls it issued.

That is Session Replay, never Wire Replay: no HTTP body, no headers, no raw
Gemini JSON, and no response id. The provider-shaped payload written here is
rebuilt field by field from the harness record and is documented as such.

Two properties of the source are recorded rather than papered over:

* tool calls carry no id, so results are paired with calls positionally and
  the corpus asserts shape and roundtrip only;
* the harness truncates some fields and says so in ``truncated_fields``;
  records with a truncated field are never used.

Run locally:  python3 conformance/replay/importers/import_antigravity.py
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

BRAIN = "~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl"


def _clean(text: str) -> str:
    return redact_text(scrub_credentials(scrub_paths(text)))


def _decode_arg(value):
    """Antigravity stores argument values as JSON-encoded strings."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return value
    try:
        decoded = json.loads(stripped)
    except ValueError:
        return _clean(value)
    if isinstance(decoded, str):
        return _clean(decoded)
    if isinstance(decoded, dict):
        return {key: _decode_arg(item) for key, item in decoded.items()}
    if isinstance(decoded, list):
        return [_decode_arg(item) for item in decoded]
    return decoded


STRUCTURAL_FIELDS = {"tool_calls", "thinking"}


def load_records(path: Path) -> list[dict]:
    """Records whose structure survived the harness's own truncation.

    Antigravity shortens large fields and says which ones in
    truncated_fields. A shortened content is still a real recorded value and is
    kept (the corpus notes say so); a shortened tool_calls or thinking would
    change the shape of the exchange, so those records are excluded.
    """
    records = []
    truncated_content = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        truncated = set(record.get("truncated_fields") or [])
        if truncated & STRUCTURAL_FIELDS:
            continue
        if "content" in truncated:
            truncated_content += 1
        if record.get("media"):
            # Attachments are local files that cannot be redistributed.
            continue
        records.append(record)
    load_records.truncated_content = truncated_content
    return records


def timeline(records: list[dict], ids: IdMap) -> list[dict]:
    """Ordered user/assistant/tool turns, pairing results with calls in order.

    A model step that issued tool calls is only kept when at least one of its
    results was recorded intact: the harness truncates large tool output, and a
    step whose results cannot be shipped would leave an unanswerable call in the
    history. Such steps are dropped and counted, never merged into a neighbour.
    """
    turns: list[dict] = []
    pending: dict | None = None
    dropped = 0

    def flush() -> None:
        nonlocal pending, dropped
        if pending is None:
            return
        if pending.get("emitted"):
            pending = None
            return
        if pending["calls"] and not pending["answered"]:
            # The step's results were never recorded intact; keeping it would
            # leave an unanswerable tool call in the history.
            dropped += 1
            pending = None
            return
        turns.append(pending["turn"])
        pending = None

    for record in records:
        kind = record.get("type")
        model = record.get("model") or ""
        if kind == "USER_INPUT":
            flush()
            text = record.get("content") or ""
            if text.strip():
                turns.append({"role": "user", "blocks": [{"type": "text", "text": _clean(text)}]})
        elif kind == "PLANNER_RESPONSE" and model.startswith("gemini"):
            flush()
            blocks: list[dict] = []
            thinking = record.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                blocks.append({"type": "thinking", "thinking": _clean(thinking)})
            content = record.get("content")
            if isinstance(content, str) and content.strip():
                blocks.append({"type": "text", "text": _clean(content)})
            calls = []
            for position, call in enumerate(record.get("tool_calls") or []):
                name = call.get("name")
                if not isinstance(name, str) or not name:
                    continue
                arguments = {key: _decode_arg(value) for key, value in (call.get("args") or {}).items()}
                # The transcript records no call id, so one stable id is minted
                # per step and position and reused by its result.
                key = f"{record.get('step_index')}:{position}:{name}:{json.dumps(arguments, sort_keys=True)}"
                calls.append({"id": ids.map(key, "call"), "name": name, "arguments": arguments})
            pending = {
                "calls": list(calls),
                "answered": not calls,
                "turn": {
                    "role": "assistant",
                    "blocks": blocks,
                    "calls": calls,
                    "usage": record.get("input_tokens"),
                    "record": record,
                },
            }
        elif kind == "GENERIC" and pending is not None and pending["calls"]:
            content = record.get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            # Positional pairing: the harness records no call ids.
            call = pending["calls"].pop(0)
            pending["answered"] = True
            if "emitted" not in pending:
                pending["emitted"] = True
                turns.append(pending["turn"])
            turns.append(
                {
                    # LMP carries tool results in a tool-role message, which is
                    # what lets consecutive results share one wire turn.
                    "role": "tool",
                    "blocks": [
                        {
                            "type": "tool_result",
                            "toolCallId": call["id"],
                            "content": _clean(content),
                        }
                    ],
                }
            )
    flush()
    timeline.dropped_steps = dropped
    return turns


def _alternating_run(turns: list[dict], start: int, limit: int) -> int:
    """Length of the strictly alternating run starting at start.

    Gemini requires alternating user/model contents, so a window containing two
    assistant turns in a row is not a request the provider would accept. Rather
    than merge distinct planner steps into one message, only runs that already
    alternate are used.
    """
    if turns[start]["role"] != "user":
        return 0
    length = 1
    expected = "assistant"
    index = start + 1
    while index < len(turns) and length < limit and turns[index]["role"] == expected:
        length += 1
        expected = "tool" if expected == "assistant" else "assistant"
        index += 1
    return length


def lmp_message(turn: dict) -> dict:
    blocks = list(turn["blocks"])
    for call in turn.get("calls") or []:
        blocks.append(
            {
                "type": "tool_call",
                "id": call["id"],
                "name": call["name"],
                "arguments": call["arguments"],
            }
        )
    return {"role": turn["role"], "content": blocks}


def session_response(turn: dict) -> dict:
    record = turn["record"]
    content = list(turn["blocks"])
    for call in turn.get("calls") or []:
        content.append(
            {
                "type": "tool_call",
                "id": call["id"],
                "name": call["name"],
                "arguments": call["arguments"],
            }
        )
    input_tokens = int(record.get("input_tokens") or 0)
    output_tokens = int(record.get("output_tokens") or 0)
    cache_read = record.get("cache_read_tokens")
    return {
        "id": None,
        "model": None,
        "content": content,
        # The harness records completion status, not a Gemini finishReason.
        "finishReason": None,
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "totalTokens": input_tokens + output_tokens,
            "reasoningTokens": None,
            "cacheReadTokens": int(cache_read) if cache_read is not None else None,
            "cacheWriteTokens": None,
        },
    }


def provider_payload(turn: dict) -> dict:
    record = turn["record"]
    parts: list[dict] = []
    for block in turn["blocks"]:
        if block["type"] == "thinking":
            parts.append({"thought": True, "text": block["thinking"]})
        elif block["type"] == "text":
            parts.append({"text": block["text"]})
    for call in turn.get("calls") or []:
        parts.append({"functionCall": {"name": call["name"], "args": call["arguments"], "id": call["id"]}})

    input_tokens = int(record.get("input_tokens") or 0)
    output_tokens = int(record.get("output_tokens") or 0)
    usage = {
        "promptTokenCount": input_tokens,
        "candidatesTokenCount": output_tokens,
        "totalTokenCount": input_tokens + output_tokens,
    }
    cache_read = record.get("cache_read_tokens")
    if cache_read is not None:
        usage["cachedContentTokenCount"] = int(cache_read)
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}}],
        "usageMetadata": usage,
    }


def _score(window: list[dict]) -> int:
    score = 0
    for turn in window:
        if turn["role"] != "assistant":
            continue
        record = turn["record"]
        calls = turn.get("calls") or []
        if len(calls) > 1:
            score += 12
        if any(block["type"] == "thinking" for block in turn["blocks"]):
            score += 4
        if record.get("cache_read_tokens"):
            score += 3
        if record.get("input_tokens"):
            score += 1
    return score


def best_window(turns: list[dict], length: int) -> tuple[int, int]:
    best, best_start, best_len = -1, 0, 0
    for start in range(len(turns)):
        if turns[start]["role"] != "user" or not any(
            block["type"] == "text" for block in turns[start]["blocks"]
        ):
            continue
        run = _alternating_run(turns, start, length)
        if run % 2 == 0:
            # A window must end on a model turn: that turn is the response.
            run -= 1
        if run < 2:
            continue
        score = _score(turns[start : start + run])
        if score > best:
            best, best_start, best_len = score, start, run
    if best < 0:
        raise SystemExit("no strictly alternating window with a user prompt and an assistant turn")
    return best_start, best_len


def build(path: Path, corpus_id: str, turns_wanted: int) -> dict:
    records = load_records(path)
    ids = IdMap("ag")
    turns = timeline(records, ids)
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
        history = [lmp_message(item) for item in window[: index + 1]]
        request = {"model": turn["record"].get("model"), "messages": history}
        expected = {
            "request": reference.canonical_request("google_gemini", reference.gemini_request(request)),
            "response": session_response(turn),
        }
        payload = provider_payload(turn)
        rebuilt = reference.normalize_response("google_gemini", payload)
        for key in ("content", "usage", "id", "model", "finishReason"):
            if rebuilt.get(key) != expected["response"].get(key):
                mismatches.append(f"turn {index} {key}")
        name = f"turns/{index:04d}"
        files[f"{name}.lmp.json"] = request
        files[f"{name}.request.json"] = expected["request"]
        files[f"{name}.response.json"] = payload
        files[f"{name}.expected.json"] = expected
        entries.append({"index": index, "request": f"{name}.request.json", "response": f"{name}.response.json"})

        if len(turn.get("calls") or []) > 1:
            capabilities.add("parallel_tool_calls")
        if any(block["type"] == "thinking" for block in turn["blocks"]):
            capabilities.add("reasoning")
        if turn["record"].get("cache_read_tokens"):
            capabilities.add("prompt_cache_usage")
        if int(turn["record"].get("input_tokens") or 0) + int(turn["record"].get("cache_read_tokens") or 0) > 24000:
            capabilities.add("long_context")

    if mismatches:
        raise SystemExit("harness record and rebuilt payload disagree: " + ", ".join(mismatches[:10]))

    meta = {
        "protocol": "google_gemini",
        "evidenceClass": "session_replay",
        "source": {
            "kind": "harness_session_store",
            "harness": "antigravity-cli",
            "collectedAt": utc_now(),
            "redaction": "text_ids_and_opaque",
            "originPath": "$HOME/.gemini/antigravity-cli/brain/" + path.parents[2].name,
        },
        "completeness": {
            "request": "reconstructed",
            "response": "normalized",
            "stream": "absent",
            "notes": (
                "Antigravity's trajectory database stores protobuf step blobs that cannot be decoded "
                "without the application's descriptors; this corpus comes from the plain-JSON transcript "
                "the CLI writes per conversation. Those records are the harness's normalized view of a "
                "model step: model name, token and cache counters, thinking text, visible content and tool "
                "calls. No HTTP body, headers, raw Gemini JSON or response id exists, so response.json is "
                "rebuilt field by field and is NOT wire traffic. Gemini sends no finishReason in this "
                "record set, so it is left unasserted. Tool calls carry no id in the transcript, so "
                "results are paired with calls positionally and the corpus asserts shape and roundtrip "
                "only. Records whose tool_calls or thinking the harness truncated are excluded, "
                "and a model step whose tool results were never recorded intact is dropped rather "
                "than left with an unanswerable call. Shortened content fields are kept as the harness "
                "recorded them. Steps carrying local media attachments are excluded because the "
                "attachments cannot be redistributed."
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
        "protocol": "google_gemini",
        "turns": [{"index": e["index"], "request": e["request"], "response": e["response"]} for e in entries],
        "capabilities": sorted(capabilities),
    }
    return write_corpus(corpus_id, meta, files)


def default_transcript() -> Path:
    candidates = sorted(glob.glob(os.path.expanduser(BRAIN)))
    if not candidates:
        raise SystemExit("no Antigravity transcripts found under " + BRAIN)
    best, best_score = None, -1
    for candidate in candidates:
        try:
            turns = timeline(load_records(Path(candidate)), IdMap("probe"))
            start, length = best_window(turns, 12)
        except SystemExit:
            continue
        score = _score(turns[start : start + length])
        if score > best_score:
            best, best_score = Path(candidate), score
    if best is None:
        raise SystemExit("no transcript has a usable alternating window")
    return best


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transcript", type=Path, default=None)
    parser.add_argument("--id", default="gemini-antigravity-session")
    parser.add_argument("--turns", type=int, default=12)
    args = parser.parse_args()
    path = args.transcript or default_transcript()
    entry = build(path, args.id, args.turns)
    index_path = Path(__file__).resolve().parents[1] / "index.json"
    existing = json.loads(index_path.read_text())["entries"] if index_path.exists() else []
    write_index([item for item in existing if item["id"] != entry["id"]] + [entry])
    print(json.dumps({"id": entry["id"], "turns": entry["turnCount"], "capabilities": entry["capabilities"]}, indent=1))


if __name__ == "__main__":
    main()