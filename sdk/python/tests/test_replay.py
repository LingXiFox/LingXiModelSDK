"""Replay conformance for the Python binding.

The corpora under conformance/replay are shared by all ten SDKs, and their
expectations come from an independent Python reference model that shares no
code with the Rust core. These tests therefore check that the ctypes bridge
marshals LMP data in and out of the core without corrupting it.
"""

import json
import os
import unittest
from pathlib import Path

from lingxi_model_sdk.ffi_bridge import RustCoreBridge

FFI_READY = RustCoreBridge().available or os.environ.get("LINGXI_REQUIRE_FFI") == "1"

ROOT = Path(__file__).resolve().parents[3]
REPLAY = ROOT / "conformance" / "replay"


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _index() -> list[dict]:
    return _load(REPLAY / "index.json")["entries"]


def _subset_mismatch(expected, actual, path: str, problems: list[str]) -> None:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            problems.append(f"{path}: expected object, got {type(actual).__name__}")
            return
        for key, value in expected.items():
            if key not in actual:
                problems.append(f"{path}.{key}: missing")
            else:
                _subset_mismatch(value, actual[key], f"{path}.{key}", problems)
        return
    if isinstance(expected, list):
        if not isinstance(actual, list):
            problems.append(f"{path}: expected array, got {type(actual).__name__}")
            return
        if len(actual) < len(expected):
            problems.append(f"{path}: expected at least {len(expected)} items, got {len(actual)}")
        for index, value in enumerate(expected):
            if index < len(actual):
                _subset_mismatch(value, actual[index], f"{path}[{index}]", problems)
        return
    if expected != actual:
        problems.append(f"{path}: expected {expected!r}, got {actual!r}")


def _comparable_response(response: dict) -> dict:
    content = []
    for block in response.get("content") or []:
        entry = {"type": block.get("type")}
        kind = block.get("type")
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


def _canonical_anthropic(payload: dict) -> dict:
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


def _fold_stream(events: list[dict]) -> dict:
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


@unittest.skipUnless(FFI_READY, "Rust core shared library not built")
class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bridge = RustCoreBridge()

    def test_normalization_matches_reference(self) -> None:
        checked = 0
        for entry in _index():
            directory = REPLAY / "corpora" / entry["id"]
            for turn in entry["files"]["turns"]:
                raw = _load(directory / turn["response"])
                expected = _load(
                    directory / turn["request"].replace(".request.json", ".expected.json")
                )
                normalized = self.bridge.normalize_response(entry["protocol"], raw)
                problems: list[str] = []
                _subset_mismatch(
                    expected["response"],
                    _comparable_response(normalized),
                    "$",
                    problems,
                )
                self.assertEqual(
                    problems,
                    [],
                    f"{entry['id']} turn {turn['index']} normalization:\n  "
                    + "\n  ".join(problems),
                )
                checked += 1
        self.assertGreater(checked, 0, "no responses were replayed")

    def test_translation_matches_reference(self) -> None:
        checked = 0
        for entry in _index():
            if entry["protocol"] not in (
                "anthropic_messages",
                "openai_responses",
                "google_gemini",
                "google_vertex_ai",
            ):
                continue
            directory = REPLAY / "corpora" / entry["id"]
            for turn in entry["files"]["turns"]:
                lmp_path = directory / turn["request"].replace(".request.json", ".lmp.json")
                if not lmp_path.is_file():
                    continue
                request = _load(lmp_path)
                translated = self.bridge.translate_request(entry["protocol"], request)
                recorded = _load(directory / turn["request"])
                expected, actual = recorded, translated
                if entry["protocol"] == "anthropic_messages":
                    expected = _canonical_anthropic(recorded)
                    actual = _canonical_anthropic(translated)
                problems: list[str] = []
                _subset_mismatch(expected, actual, "$", problems)
                self.assertEqual(
                    problems,
                    [],
                    f"{entry['id']} turn {turn['index']} translation:\n  "
                    + "\n  ".join(problems),
                )
                checked += 1
        self.assertGreater(checked, 0, "no translated turns were replayed")

    def test_stream_matches_reference(self) -> None:
        checked = 0
        for entry in _index():
            if not entry.get("stream"):
                continue
            directory = REPLAY / "corpora" / entry["id"]
            expectations = _load(directory / entry["files"]["expectations"])
            for turn in entry["files"]["turns"]:
                frames = _load(directory / turn["streamFrames"])
                events = self.bridge.normalize_stream_events(entry["protocol"], frames)
                expected = next(
                    item["expectedStream"]
                    for item in expectations["turns"]
                    if item["index"] == turn["index"]
                )
                self.assertEqual(
                    _fold_stream(events),
                    expected,
                    f"{entry['id']} turn {turn['index']}: reassembled stream disagrees",
                )
                checked += 1
        self.assertGreater(checked, 0, "no streams were replayed")


if __name__ == "__main__":
    unittest.main()