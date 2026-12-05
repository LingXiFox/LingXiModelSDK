"""Shared job generation and result checking for the FFI binding replay runs.

Every language binding exposes the same three operations (translate_request,
normalize_response, normalize_stream_events). Rather than re-implement the
assertions seven times, each binding gets a tiny dumper that executes a job list
and prints its results; this module builds the jobs from the shared corpus and
checks every result against the same independent expectations.

The CLI lives in run.py so importing this module has no side effects.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REPLAY = ROOT / "conformance" / "replay"
CORPORA = REPLAY / "corpora"

TRANSLATABLE = (
    "anthropic_messages",
    "openai_responses",
    "google_gemini",
    "google_vertex_ai",
)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def build_jobs() -> tuple[list[dict], dict[str, dict]]:
    """Return (jobs, expectations) keyed by job id."""
    jobs: list[dict] = []
    expected: dict[str, dict] = {}
    for entry in load(REPLAY / "index.json")["entries"]:
        directory = CORPORA / entry["id"]
        protocol = entry["protocol"]
        stream_expectations = None
        if entry.get("stream"):
            stream_expectations = {
                item["index"]: item["expectedStream"]
                for item in load(directory / entry["files"]["expectations"])["turns"]
            }
        for turn in entry["files"]["turns"]:
            index = turn["index"]
            response = load(directory / turn["response"])
            expected_response = load(
                directory / turn["request"].replace(".request.json", ".expected.json")
            )["response"]
            job_id = f"normalize:{entry['id']}:{index}"
            jobs.append({"id": job_id, "kind": "normalize", "protocol": protocol, "payload": response})
            expected[job_id] = {"kind": "normalize", "value": expected_response}

            lmp_name = turn["request"].replace(".request.json", ".lmp.json")
            lmp_path = directory / lmp_name
            if protocol in TRANSLATABLE and lmp_path.is_file():
                job_id = f"translate:{entry['id']}:{index}"
                jobs.append(
                    {
                        "id": job_id,
                        "kind": "translate",
                        "protocol": protocol,
                        "payload": load(lmp_path),
                    }
                )
                expected[job_id] = {
                    "kind": "translate",
                    "value": load(directory / turn["request"]),
                }

            if turn.get("streamFrames") and stream_expectations is not None:
                job_id = f"stream:{entry['id']}:{index}"
                jobs.append(
                    {
                        "id": job_id,
                        "kind": "stream",
                        "protocol": protocol,
                        "payload": load(directory / turn["streamFrames"]),
                    }
                )
                expected[job_id] = {"kind": "stream", "value": stream_expectations[index]}
    return jobs, expected


# --------------------------------------------------------------------------
# Result shaping and comparison
# --------------------------------------------------------------------------


def subset_mismatch(expected, actual, path: str, problems: list[str]) -> None:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            problems.append(f"{path}: expected object, got {type(actual).__name__}")
            return
        for key, value in expected.items():
            if key not in actual:
                problems.append(f"{path}.{key}: missing")
            else:
                subset_mismatch(value, actual[key], f"{path}.{key}", problems)
        return
    if isinstance(expected, list):
        if not isinstance(actual, list):
            problems.append(f"{path}: expected array, got {type(actual).__name__}")
            return
        if len(actual) < len(expected):
            problems.append(f"{path}: expected at least {len(expected)} items, got {len(actual)}")
        for index, value in enumerate(expected):
            if index < len(actual):
                subset_mismatch(value, actual[index], f"{path}[{index}]", problems)
        return
    if expected != actual:
        problems.append(f"{path}: expected {expected!r}, got {actual!r}")


def comparable_response(response: dict) -> dict:
    content = []
    for block in response.get("content") or []:
        kind = block.get("type")
        entry: dict = {"type": kind}
        if kind == "text":
            entry["text"] = block.get("text", "")
        elif kind == "thinking":
            entry["thinking"] = block.get("thinking", "")
        elif kind == "tool_call":
            entry["id"] = block.get("id", "")
            entry["name"] = block.get("name", "")
            entry["arguments"] = block.get("arguments", {})
        elif kind == "tool_result":
            entry["toolCallId"] = block.get("toolCallId", "")
            entry["content"] = block.get("content", "")
        if block.get("signature") is not None:
            entry["signature"] = block["signature"]
        content.append(entry)
    usage = response.get("usage") or {}
    return {
        "id": response.get("id") or None,
        "model": response.get("model") or None,
        "content": content,
        "finishReason": response.get("finishReason") or None,
        "usage": {
            "inputTokens": usage.get("inputTokens", 0),
            "outputTokens": usage.get("outputTokens", 0),
            "totalTokens": usage.get("totalTokens", 0),
            "reasoningTokens": usage.get("reasoningTokens"),
            "cacheReadTokens": usage.get("cacheReadTokens"),
            "cacheWriteTokens": usage.get("cacheWriteTokens"),
        },
    }


def canonical_anthropic(payload: dict) -> dict:
    def flatten(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") == "text":
                    parts.append(item.get("text") or "")
            return "\n".join(parts)
        return value

    out = dict(payload)
    if "system" in out:
        out["system"] = flatten(out["system"])
    messages = []
    for message in out.get("messages") or []:
        blocks = []
        for block in message.get("content") or []:
            if block.get("type") == "tool_result":
                block = {**block, "content": flatten(block.get("content"))}
            blocks.append(block)
        messages.append({**message, "content": blocks})
    out["messages"] = messages
    return out


def fold_stream(events: list[dict]) -> dict:
    message_id = None
    text = ""
    thinking = ""
    order: list[int] = []
    calls: dict[int, dict] = {}
    signatures: list[list[str]] = []
    finish = None
    usage = None

    for event in events:
        kind = event.get("type")
        if kind == "message_start":
            if event.get("id") is not None:
                message_id = event["id"]
        elif kind == "text_delta":
            text += event.get("delta") or ""
            if event.get("signature") is not None:
                signatures.append(["text", event["signature"]])
        elif kind == "thinking_delta":
            thinking += event.get("delta") or ""
            if event.get("signature") is not None:
                signatures.append(["thinking", event["signature"]])
        elif kind == "tool_call_delta":
            index = event.get("index", 0)
            call = calls.get(index)
            if call is None:
                call = {"index": index, "id": None, "name": None, "arguments": ""}
                calls[index] = call
                order.append(index)
            if event.get("id") is not None:
                call["id"] = event["id"]
            if event.get("name") is not None:
                call["name"] = event["name"]
            call["arguments"] += event.get("argumentsDelta") or ""
            if event.get("signature") is not None:
                signatures.append(["tool_call", event["signature"]])
        elif kind == "usage":
            update = event.get("usage") or {}
            if usage is None:
                usage = {
                    "inputTokens": 0,
                    "outputTokens": 0,
                    "totalTokens": None,
                    "reasoningTokens": None,
                    "cacheReadTokens": None,
                    "cacheWriteTokens": None,
                }
            for key in ("inputTokens", "outputTokens"):
                if update.get(key):
                    usage[key] = update[key]
            for key in ("totalTokens", "reasoningTokens", "cacheReadTokens", "cacheWriteTokens"):
                if update.get(key) is not None:
                    usage[key] = update[key]
        elif kind == "message_end":
            finish = event.get("finishReason")

    tool_calls = []
    for index in order:
        call = dict(calls[index])
        arguments = call["arguments"]
        if arguments:
            try:
                parsed = json.loads(arguments)
            except ValueError:
                parsed = {}
            call["arguments"] = parsed if isinstance(parsed, dict) else {}
        else:
            call["arguments"] = {}
        tool_calls.append(call)

    if usage is not None and usage.get("totalTokens") is None:
        usage["totalTokens"] = usage["inputTokens"] + usage["outputTokens"]

    return {
        "id": message_id,
        "text": text,
        "thinking": thinking,
        "toolCalls": tool_calls,
        "signatures": signatures,
        "finishReason": finish,
        "usage": usage,
    }


def check_result(job: dict, expectation: dict, result: dict) -> list[str]:
    if not result.get("ok"):
        return [f"binding error: {result.get('error')}"]
    value = result.get("value")
    kind = expectation["kind"]
    if kind == "normalize":
        problems: list[str] = []
        subset_mismatch(expectation["value"], comparable_response(value), "$", problems)
        return problems
    if kind == "translate":
        expected, actual = expectation["value"], value
        if job["protocol"] == "anthropic_messages":
            expected = canonical_anthropic(expected)
            actual = canonical_anthropic(actual)
        problems = []
        subset_mismatch(expected, actual, "$", problems)
        return problems
    if kind == "stream":
        folded = fold_stream(value)
        if folded == expectation["value"]:
            return []
        return [
            "reassembled stream disagrees: expected "
            + json.dumps(expectation["value"], ensure_ascii=False)[:600]
            + " got "
            + json.dumps(folded, ensure_ascii=False)[:600]
        ]
    return [f"unknown job kind {kind}"]


