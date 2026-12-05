"""Derive streaming corpora from the recorded non-streaming responses.

No SSE frames were captured on this host, so the delta segmentation below is
authored from each provider's streaming specification. It is therefore NOT
original wire traffic and every corpus built here is labelled 'synthetic_mock'
with completeness.stream = 'reconstructed'.

What *is* real is the payload being streamed: text, thinking, tool-call
arguments and usage counters all come from the recorded provider responses. A
turn's stream is folded back with the independent reference model
(reference.stream_events + reference.summarize_stream) and asserted to
reassemble the same message that reference.normalize_response produces from
the recorded response -- so the frames cannot drift away from real data.

    python3 conformance/replay/importers/make_stream_corpus.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402
import reference  # noqa: E402

# Deliberately awkward piece sizes: the client must reassemble fragments that
# split JSON tokens, words and (for multibyte text) UTF-8 sequences.
PIECES = (11, 5, 17, 3, 23, 7)
ARG_PIECES = (9, 4, 15, 6, 21)

# Capabilities a reconstructed stream can still demonstrate per protocol. The
# OpenAI Responses stream has no channel for an opaque reasoning signature, so
# opaque_state_roundtrip is dropped there instead of being faked.
DROP_CAPABILITIES = {
    "openai_responses": {"opaque_state_roundtrip"},
}


def _split(text: str, sizes=PIECES) -> list[str]:
    out: list[str] = []
    offset = 0
    position = 0
    while offset < len(text):
        size = sizes[position % len(sizes)]
        out.append(text[offset : offset + size])
        offset += size
        position += 1
    return out


def _frame(event: str, data: dict, frame_id: str | None = None) -> dict:
    return {
        "event": event,
        "data": json.dumps(data, ensure_ascii=False, separators=(",", ":")),
        "id": frame_id,
    }


def anthropic_frames(response: dict) -> list[dict]:
    """Build an Anthropic Messages SSE sequence from a recorded response."""
    frames: list[dict] = []
    usage = response.get("usage") or {}
    start_usage = {
        key: usage[key]
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        if key in usage
    }
    frames.append(
        _frame(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": response.get("id"),
                    "type": "message",
                    "role": "assistant",
                    "model": response.get("model"),
                    "content": [],
                    "stop_reason": None,
                    "usage": start_usage,
                },
            },
        )
    )
    for index, block in enumerate(response.get("content") or []):
        kind = block.get("type")
        if kind == "thinking":
            frames.append(
                _frame(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "thinking", "thinking": ""},
                    },
                )
            )
            for piece in _split(block.get("thinking") or ""):
                frames.append(
                    _frame(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "thinking_delta", "thinking": piece},
                        },
                    )
                )
            if block.get("signature"):
                frames.append(
                    _frame(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "signature_delta", "signature": block["signature"]},
                        },
                    )
                )
            frames.append(
                _frame("content_block_stop", {"type": "content_block_stop", "index": index})
            )
        elif kind == "text":
            frames.append(
                _frame(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            )
            for piece in _split(block.get("text") or ""):
                frames.append(
                    _frame(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "text_delta", "text": piece},
                        },
                    )
                )
            frames.append(
                _frame("content_block_stop", {"type": "content_block_stop", "index": index})
            )
        elif kind == "tool_use":
            frames.append(
                _frame(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {
                            "type": "tool_use",
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "input": {},
                        },
                    },
                )
            )
            arguments = json.dumps(block.get("input", {}), separators=(",", ":"), ensure_ascii=False)
            for piece in _split(arguments, ARG_PIECES):
                frames.append(
                    _frame(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "input_json_delta", "partial_json": piece},
                        },
                    )
                )
            frames.append(
                _frame("content_block_stop", {"type": "content_block_stop", "index": index})
            )

    delta_usage = {key: usage[key] for key in ("output_tokens",) if key in usage}
    frames.append(
        _frame(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": response.get("stop_reason")},
                "usage": delta_usage,
            },
        )
    )
    frames.append(_frame("message_stop", {"type": "message_stop"}))
    return frames


def responses_frames(response: dict) -> list[dict]:
    """Build an OpenAI Responses SSE sequence from a recorded response."""
    frames: list[dict] = [
        _frame("response.created", {"type": "response.created", "response": {"id": response.get("id")}})
    ]
    output_index = 0
    for item in response.get("output") or []:
        kind = item.get("type")
        if kind == "reasoning":
            text = "\n".join(part.get("text") or "" for part in item.get("summary") or [])
            for piece in _split(text):
                frames.append(
                    _frame(
                        "response.reasoning_summary_text.delta",
                        {
                            "type": "response.reasoning_summary_text.delta",
                            "output_index": output_index,
                            "delta": piece,
                        },
                    )
                )
            output_index += 1
        elif kind == "message":
            text = "".join(part.get("text") or "" for part in item.get("content") or [])
            for piece in _split(text):
                frames.append(
                    _frame(
                        "response.output_text.delta",
                        {"type": "response.output_text.delta", "output_index": output_index, "delta": piece},
                    )
                )
            output_index += 1
        elif kind == "function_call":
            frames.append(
                _frame(
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": output_index,
                        "item": {
                            "type": "function_call",
                            "id": item.get("id"),
                            "call_id": item.get("call_id"),
                            "name": item.get("name"),
                            "arguments": "",
                        },
                    },
                )
            )
            for piece in _split(item.get("arguments") or "{}", ARG_PIECES):
                frames.append(
                    _frame(
                        "response.function_call_arguments.delta",
                        {
                            "type": "response.function_call_arguments.delta",
                            "output_index": output_index,
                            "delta": piece,
                        },
                    )
                )
            output_index += 1
    usage = response.get("usage") or {}
    frames.append(
        _frame(
            "response.completed",
            {
                "type": "response.completed",
                "response": {
                    "id": response.get("id"),
                    "status": response.get("status"),
                    "usage": usage,
                },
            },
        )
    )
    return frames




def gemini_frames(response: dict) -> list[dict]:
    """Build a Gemini streamGenerateContent SSE sequence from a recorded response.

    Gemini streams one candidate chunk per frame and carries usageMetadata in
    the final chunk, so the frame order below mirrors the wire format: parts
    first, then the finish reason and usage together.
    """
    frames: list[dict] = []
    candidate = (response.get("candidates") or [{}])[0]
    parts = ((candidate.get("content") or {}).get("parts")) or []
    for part in parts:
        if part.get("thought") is True:
            for piece in _split(part.get("text") or ""):
                frames.append(
                    _frame(
                        None,
                        {
                            "candidates": [
                                {"content": {"role": "model", "parts": [{"thought": True, "text": piece}]}}
                            ]
                        },
                    )
                )
        elif isinstance(part.get("text"), str):
            for piece in _split(part["text"]):
                frames.append(
                    _frame(
                        None,
                        {"candidates": [{"content": {"role": "model", "parts": [{"text": piece}]}}]},
                    )
                )
        elif isinstance(part.get("functionCall"), dict):
            call = part["functionCall"]
            frames.append(
                _frame(
                    None,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": call.get("name"),
                                                "args": call.get("args", {}),
                                                **({"id": call["id"]} if call.get("id") else {}),
                                            }
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )
            )
    final: dict = {"candidates": [{"content": {"role": "model", "parts": []}}]}
    if candidate.get("finishReason"):
        final["candidates"][0]["finishReason"] = candidate["finishReason"]
    usage = response.get("usageMetadata")
    if usage:
        final["usageMetadata"] = usage
    frames.append(_frame(None, final))
    return frames

BUILDERS = {
    "anthropic_messages": anthropic_frames,
    "openai_responses": responses_frames,
    "google_gemini": gemini_frames,
}


def _comparable_from_normalized(normalized: dict) -> dict:
    content = normalized["content"]
    return {
        "id": normalized.get("id"),
        "text": "".join(b.get("text", "") for b in content if b["type"] == "text"),
        "thinking": "".join(b.get("thinking", "") for b in content if b["type"] == "thinking"),
        "toolCalls": [
            {"id": b.get("id"), "name": b.get("name"), "arguments": b.get("arguments")}
            for b in content
            if b["type"] == "tool_call"
        ],
        "finishReason": normalized.get("finishReason"),
        "usage": normalized.get("usage"),
    }


def _comparable_from_summary(summary: dict) -> dict:
    return {
        "id": summary["id"],
        "text": summary["text"],
        "thinking": summary["thinking"],
        "toolCalls": [
            {"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in summary["toolCalls"]
        ],
        "finishReason": summary["finishReason"],
        "usage": summary["usage"],
    }


def _cross_check(protocol: str, index: int, response: dict, frames: list[dict]) -> dict:
    """Fold the frames back and prove they reassemble the recorded message."""
    summary = reference.summarize_stream(reference.stream_events(protocol, frames))
    target = _comparable_from_normalized(reference.normalize_response(protocol, response))
    got = _comparable_from_summary(summary)
    if got != target:
        differing = [k for k in target if target[k] != got.get(k)]
        detail = {k: {"expected": target[k], "stream": got.get(k)} for k in differing}
        raise SystemExit(
            "turn " + str(index) + ": reconstructed stream disagrees with recorded response on " + repr(differing) + "\n"
            + json.dumps(detail, indent=2, ensure_ascii=False)[:1200]
        )
    return summary


def build_corpus(source_id: str, source_entry: dict) -> tuple[str, dict, dict]:
    protocol = source_entry["protocol"]
    builder = BUILDERS[protocol]
    source_dir = common.CORPORA / source_id
    corpus_id = source_id + "-stream"

    files: dict[str, object] = {}
    turn_meta: list[dict] = []
    expected_turns: list[dict] = []

    for turn in source_entry["files"]["turns"]:
        index = turn["index"]
        stem = Path(turn["request"]).name[: -len(".request.json")]
        response = json.loads((source_dir / turn["response"]).read_text(encoding="utf-8"))
        frames = builder(response)
        summary = _cross_check(protocol, index, response, frames)

        frames_name = "turns/" + stem + ".frames.json"
        files[frames_name] = frames
        for suffix in (".request.json", ".response.json", ".expected.json", ".lmp.json"):
            rel = "turns/" + stem + suffix
            path = source_dir / rel
            if path.is_file():
                files[rel] = json.loads(path.read_text(encoding="utf-8"))
        turn_meta.append(
            {
                "index": index,
                "request": turn["request"],
                "response": turn["response"],
                "streamFrames": frames_name,
            }
        )
        expected_turns.append(
            {
                "index": index,
                "request": turn["request"],
                "response": turn["response"],
                "streamFrames": frames_name,
                "expectedStream": summary,
            }
        )

    files["expectations.json"] = {
        "schemaVersion": "1.0",
        "corpus": corpus_id,
        "protocol": protocol,
        "turns": expected_turns,
    }

    capabilities = sorted(
        set(source_entry["capabilities"])
        - DROP_CAPABILITIES.get(protocol, set())
        | {"usage_totals"}
    )

    notes = (
        "Streaming frames are reconstructed from the recorded non-streaming responses "
        "using the provider streaming spec; no SSE bytes were captured on the source host. "
        "Text, thinking, tool arguments and usage are the recorded values, and every turn is "
        "checked to fold back into the same message as the recorded response, but this corpus "
        "must never be cited as original wire traffic."
    )
    if DROP_CAPABILITIES.get(protocol):
        notes += " Capabilities dropped for the stream: " + ", ".join(sorted(DROP_CAPABILITIES[protocol])) + "."

    meta = {
        "schemaVersion": "1.0",
        "id": corpus_id,
        "protocol": protocol,
        "evidenceClass": "synthetic_mock",
        "source": {
            "kind": "spec_derived",
            "harness": "conformance/replay/importers/make_stream_corpus.py",
            "harnessVersion": "1",
            "collectedAt": source_entry["source"]["collectedAt"],
            "redaction": source_entry["source"]["redaction"],
            "originPath": "conformance/replay/corpora/" + source_id,
        },
        "completeness": {
            "request": source_entry["completeness"]["request"],
            "response": source_entry["completeness"]["response"],
            "stream": "reconstructed",
            "notes": notes,
        },
        "capabilities": capabilities,
        "framing": "sse",
        "stream": True,
        "turnCount": len(turn_meta),
        "files": {"turns": turn_meta, "expectations": "expectations.json"},
    }
    return corpus_id, meta, files


def main() -> None:
    index = json.loads(common.INDEX.read_text(encoding="utf-8"))
    entries = list(index["entries"])
    by_id = {entry["id"]: entry for entry in entries}
    generated = []
    for entry in list(entries):
        if entry["protocol"] not in BUILDERS:
            continue
        if entry["evidenceClass"] == "synthetic_mock":
            continue
        corpus_id, meta, files = build_corpus(entry["id"], entry)
        new_entry = common.write_corpus(corpus_id, meta, files)
        by_id[corpus_id] = new_entry
        generated.append(corpus_id)
    common.write_index(list(by_id.values()))
    print("wrote " + ", ".join(generated))


if __name__ == "__main__":
    main()
