"""Independent LMP reference model for replay expectations.

This module deliberately shares no code with the Rust core, the SDKs or the
C ABI. Replay expectations must come from something other than the
implementation under test, so the rules below are transcribed from
specs/lmp-v1.md and the provider wire protocols, not from adapters.rs.

Any divergence between this model and a shipping SDK is a real finding, not a
test bug: either the spec is ambiguous (fix the spec) or the adapter is wrong.
"""

from __future__ import annotations

import json
from typing import Any


def _get(value: Any, *path) -> Any:
    """Walk nested dicts and lists; integer keys index into arrays.

    Provider frames nest candidates/choices in arrays, so a path walker that
    only understands dict keys silently returns None for the entire Gemini,
    Vertex and Bedrock streams.
    """
    for key in path:
        if isinstance(value, dict):
            value = value.get(key)
        elif isinstance(value, list) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            return None
    return value


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _parse_arguments(raw: Any) -> dict:
    """OpenAI ships tool arguments as a JSON string; malformed ones become {}."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# --------------------------------------------------------------------------
# Response normalization
# --------------------------------------------------------------------------


def anthropic_messages(raw: dict) -> dict:
    content: list[dict] = []
    for block in raw.get("content") or []:
        kind = block.get("type")
        if kind == "thinking":
            entry = {"type": "thinking", "thinking": block.get("thinking") or ""}
            if block.get("signature") is not None:
                entry["signature"] = block["signature"]
            content.append(entry)
        elif kind == "text":
            content.append({"type": "text", "text": block.get("text") or ""})
        elif kind == "tool_use":
            content.append(
                {
                    "type": "tool_call",
                    "id": block.get("id") or "",
                    "name": block.get("name") or "",
                    "arguments": block.get("input", {}),
                }
            )
    usage = raw.get("usage") or {}
    in_tok = _int(usage.get("input_tokens"))
    out_tok = _int(usage.get("output_tokens"))
    return {
        "id": _str(raw.get("id")),
        "model": _str(raw.get("model")),
        "content": content,
        "finishReason": _str(raw.get("stop_reason")),
        "usage": {
            "inputTokens": in_tok,
            "outputTokens": out_tok,
            "totalTokens": in_tok + out_tok,
            "reasoningTokens": None,
            "cacheReadTokens": _opt_int(usage.get("cache_read_input_tokens")),
            "cacheWriteTokens": _opt_int(usage.get("cache_creation_input_tokens")),
        },
    }


def openai_chat_completions(raw: dict) -> dict:
    choices = raw.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ValueError("missing choices[0]")
    choice = choices[0]
    message = choice.get("message") or {}
    content: list[dict] = []
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        content.append({"type": "thinking", "thinking": reasoning})
    text = message.get("content")
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        content.append(
            {
                "type": "tool_call",
                "id": call.get("id") or "",
                "name": function.get("name") or "",
                "arguments": _parse_arguments(function.get("arguments")),
            }
        )
    usage = raw.get("usage") or {}
    prompt = _int(usage.get("prompt_tokens"))
    completion = _int(usage.get("completion_tokens"))
    return {
        "id": _str(raw.get("id")),
        "model": _str(raw.get("model")),
        "content": content,
        "finishReason": _str(choice.get("finish_reason")),
        "usage": {
            "inputTokens": prompt,
            "outputTokens": completion,
            "totalTokens": _int(usage.get("total_tokens")),
            "reasoningTokens": _opt_int(_get(usage, "completion_tokens_details", "reasoning_tokens")),
            "cacheReadTokens": _opt_int(_get(usage, "prompt_tokens_details", "cached_tokens")),
            "cacheWriteTokens": None,
        },
    }


def openai_responses(raw: dict) -> dict:
    content: list[dict] = []
    for item in raw.get("output") or []:
        kind = item.get("type")
        if kind == "reasoning":
            summary = item.get("summary") or []
            text = "\n".join(part.get("text") or "" for part in summary if isinstance(part, dict))
            entry: dict[str, Any] = {"type": "thinking", "thinking": text}
            if item.get("encrypted_content") is not None:
                entry["signature"] = item["encrypted_content"]
            if text or entry.get("signature") is not None:
                content.append(entry)
        elif kind == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]:
                    content.append({"type": "text", "text": part["text"]})
        elif kind == "function_call":
            content.append(
                {
                    "type": "tool_call",
                    "id": item.get("call_id") or "",
                    "name": item.get("name") or "",
                    "arguments": _parse_arguments(item.get("arguments")),
                }
            )
    usage = raw.get("usage") or {}
    return {
        "id": _str(raw.get("id")),
        "model": _str(raw.get("model")),
        "content": content,
        "finishReason": _str(raw.get("status")),
        "usage": {
            "inputTokens": _int(usage.get("input_tokens")),
            "outputTokens": _int(usage.get("output_tokens")),
            "totalTokens": _int(usage.get("total_tokens")),
            "reasoningTokens": _opt_int(_get(usage, "output_tokens_details", "reasoning_tokens")),
            "cacheReadTokens": _opt_int(_get(usage, "input_tokens_details", "cached_tokens")),
            "cacheWriteTokens": None,
        },
    }


NORMALIZERS = {
    "anthropic_messages": anthropic_messages,
    "openai_chat_completions": openai_chat_completions,
    "openai_responses": openai_responses,
}


def normalize_response(protocol: str, raw: dict) -> dict:
    normalizer = NORMALIZERS.get(protocol)
    if normalizer is None:
        raise NotImplementedError("no independent reference for " + protocol)
    return normalizer(raw)


# --------------------------------------------------------------------------
# Request translation for the assistant turn of a replayed session
# --------------------------------------------------------------------------


def _content_blocks(message: dict) -> list[dict]:
    return message.get("content") or []


def anthropic_request(request: dict) -> dict:
    system: list[str] = []
    out: list[dict] = []
    for message in request.get("messages") or []:
        role = message.get("role")
        blocks: list[dict] = []
        for block in _content_blocks(message):
            kind = block.get("type")
            if role == "system":
                if kind == "text":
                    system.append(block.get("text", ""))
                continue
            if kind == "text":
                blocks.append({"type": "text", "text": block.get("text", "")})
            elif kind == "thinking":
                entry = {"type": "thinking", "thinking": block.get("thinking", "")}
                if block.get("signature") is not None:
                    entry["signature"] = block["signature"]
                blocks.append(entry)
            elif kind == "tool_call":
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": block.get("id", ""),
                        "name": block.get("name", ""),
                        "input": block.get("arguments", {}),
                    }
                )
            elif kind == "tool_result":
                blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.get("toolCallId", ""),
                        "content": [{"type": "text", "text": block.get("content", "")}],
                    }
                )
        if role == "system":
            continue
        out.append({"role": "assistant" if role == "assistant" else "user", "content": blocks})
    body: dict[str, Any] = {"model": request.get("model"), "messages": out}
    if system:
        body["system"] = system
    return body


def responses_request(request: dict) -> dict:
    items: list[dict] = []
    for message in request.get("messages") or []:
        role = message.get("role")
        item_role = "assistant" if role == "assistant" else ("system" if role == "system" else "user")
        parts: list[dict] = []

        def flush() -> None:
            nonlocal parts
            if parts:
                items.append({"role": item_role, "content": parts})
                parts = []

        for block in _content_blocks(message):
            kind = block.get("type")
            if kind == "text":
                parts.append({"type": "input_text", "text": block.get("text", "")})
            elif kind == "thinking":
                flush()
                item = {"type": "reasoning", "summary": [{"type": "summary_text", "text": block.get("thinking", "")}]}
                if block.get("signature") is not None:
                    item["encrypted_content"] = block["signature"]
                items.append(item)
            elif kind == "tool_call":
                flush()
                items.append(
                    {
                        "type": "function_call",
                        "call_id": block.get("id", ""),
                        "name": block.get("name", ""),
                        "arguments": _json_compact(block.get("arguments", {})),
                    }
                )
            elif kind == "tool_result":
                flush()
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": block.get("toolCallId", ""),
                        "output": block.get("content", ""),
                    }
                )
        flush()
    return {"model": request.get("model"), "input": items}


REQUEST_TRANSLATORS = {
    "anthropic_messages": anthropic_request,
    "openai_responses": responses_request,
}


def translate_request(protocol: str, request: dict) -> dict:
    translator = REQUEST_TRANSLATORS.get(protocol)
    if translator is None:
        raise NotImplementedError("no independent request reference for " + protocol)
    return translator(request)


def _flatten_text(value):
    """Project a string | [text blocks] | [strings] field onto a single string."""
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


def canonical_request(protocol: str, payload: dict) -> dict:
    """Collapse dual string|array fields so one comparison covers both forms.

    The Anthropic Messages API accepts `system` and `tool_result.content` as
    either a string or an array of text blocks; both are protocol-valid, and the
    captured traffic used the array form, which is what this reference emits.
    Comparing a corpus against an implementation would otherwise depend on
    which valid form that implementation happens to choose, so the corpus stores
    this canonical (string) projection. The choice is representational, not a
    fidelity defect, and it is recorded in the corpus notes.
    """
    if protocol != "anthropic_messages":
        return payload
    out = dict(payload)
    if "system" in out:
        out["system"] = _flatten_text(out["system"])
    messages = []
    for message in out.get("messages") or []:
        blocks = []
        for block in message.get("content") or []:
            if block.get("type") == "tool_result":
                block = {**block, "content": _flatten_text(block.get("content"))}
            blocks.append(block)
        messages.append({**message, "content": blocks})
    out["messages"] = messages
    return out
# --------------------------------------------------------------------------
# Stream normalization (independent of the SDK implementations)
# --------------------------------------------------------------------------
#
# The LMP stream catalogue is small and ordered:
#   message_start, thinking_delta, text_delta, tool_call_delta, usage,
#   message_end, error.
# Each provider's recorded frames are mapped onto those events here so a replay
# expectation never comes from the code under test.

import json as _json


def _frame_payload(frame):
    data = frame.get("data")
    if isinstance(data, (dict, list)):
        return data
    try:
        return _json.loads(data)
    except (TypeError, ValueError):
        return None


def _unwrap_bedrock(frame, value):
    if not isinstance(value, dict) or len(value) != 1:
        return value
    name, body = next(iter(value.items()))
    if name.startswith(("contentBlock", "message", "metadata")):
        return body
    return value


def _usage_record(usage):
    # Chat Completions nests reasoning/cache counters in *_tokens_details;
    # Anthropic and Bedrock put them at the top level under snake_case.
    return {
        "inputTokens": usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0,
        "outputTokens": usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0,
        "totalTokens": usage.get("total_tokens"),
        "reasoningTokens": _opt_int(
            usage.get("reasoning_tokens")
            if usage.get("reasoning_tokens") is not None
            else _get(usage, "completion_tokens_details", "reasoning_tokens")
        ),
        "cacheReadTokens": _opt_int(
            usage.get("cache_read_tokens")
            if usage.get("cache_read_tokens") is not None
            else _get(usage, "prompt_tokens_details", "cached_tokens")
        ),
        "cacheWriteTokens": _opt_int(usage.get("cache_write_tokens")),
    }


def stream_events(protocol, frames):
    """Map recorded provider frames onto LMP stream events, in wire order."""
    events = []
    started = False
    ended = False
    terminal = False
    tool_index = 0

    def start(message_id):
        nonlocal started
        if not started:
            started = True
            events.append({"type": "message_start", "id": message_id})

    def end(reason):
        nonlocal ended, terminal
        terminal = True
        if not ended:
            ended = True
            events.append({"type": "message_end", "finishReason": reason})

    for frame in frames:
        value = _frame_payload(frame)
        if value is None:
            if str(frame.get("data") or "").strip() == "[DONE]":
                # The OpenAI sentinel is not a terminal frame, but it does prove
                # the provider finished.
                terminal = True
            continue
        name = frame.get("event") or ""
        if isinstance(value, dict):
            name = name or value.get("type") or ""

        if protocol == "aws_bedrock":
            value = _unwrap_bedrock(frame, value)

        if protocol in ("openai_chat_completions", "azure_openai"):
            choices = (value or {}).get("choices") or []
            if choices:
                choice = choices[0]
                delta = choice.get("delta") or {}
                if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
                    start(None)
                    events.append({"type": "thinking_delta", "delta": delta["reasoning_content"]})
                if isinstance(delta.get("content"), str) and delta["content"]:
                    start(None)
                    events.append({"type": "text_delta", "delta": delta["content"]})
                for position, call in enumerate(delta.get("tool_calls") or []):
                    start(None)
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": call.get("index", position),
                            "id": call.get("id"),
                            "name": (call.get("function") or {}).get("name"),
                            "argumentsDelta": (call.get("function") or {}).get("arguments") or "",
                        }
                    )
                if choice.get("finish_reason"):
                    end(choice["finish_reason"])
            if (value or {}).get("usage"):
                events.append({"type": "usage", "usage": _usage_record(value["usage"])})

        elif protocol == "openai_responses":
            if name == "response.created":
                start(_get(value, "response", "id"))
            elif name == "response.output_text.delta":
                start(None)
                events.append({"type": "text_delta", "delta": value.get("delta") or ""})
            elif name in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                start(None)
                events.append({"type": "thinking_delta", "delta": value.get("delta") or ""})
            elif name == "response.output_item.added":
                item = value.get("item") or {}
                if item.get("type") == "function_call":
                    start(None)
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": value.get("output_index", 0),
                            "id": item.get("call_id") or item.get("id"),
                            "name": item.get("name"),
                            "argumentsDelta": "",
                        }
                    )
            elif name == "response.function_call_arguments.delta":
                events.append(
                    {
                        "type": "tool_call_delta",
                        "index": value.get("output_index", 0),
                        "id": None,
                        "name": None,
                        "argumentsDelta": value.get("delta") or "",
                    }
                )
            elif name == "response.completed":
                usage = _get(value, "response", "usage") or {}
                if usage:
                    events.append(
                        {
                            "type": "usage",
                            "usage": {
                                "inputTokens": usage.get("input_tokens", 0),
                                "outputTokens": usage.get("output_tokens", 0),
                                "totalTokens": usage.get("total_tokens"),
                                "reasoningTokens": _opt_int(
                                    _get(usage, "output_tokens_details", "reasoning_tokens")
                                ),
                                "cacheReadTokens": _opt_int(
                                    _get(usage, "input_tokens_details", "cached_tokens")
                                ),
                                "cacheWriteTokens": None,
                            },
                        }
                    )
                end(_get(value, "response", "status"))

        elif protocol == "anthropic_messages":
            if name == "message_start":
                start(_get(value, "message", "id"))
                usage = _get(value, "message", "usage") or {}
                if usage:
                    events.append({"type": "usage", "usage": _anthropic_stream_usage(usage)})
            elif name == "content_block_start":
                block = value.get("content_block") or {}
                if block.get("type") == "tool_use":
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": value.get("index", 0),
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "argumentsDelta": "",
                        }
                    )
                elif block.get("type") == "thinking" and block.get("signature"):
                    events.append(
                        {
                            "type": "thinking_delta",
                            "delta": "",
                            "signature": block["signature"],
                        }
                    )
            elif name == "content_block_delta":
                delta = value.get("delta") or {}
                kind = delta.get("type")
                if kind == "thinking_delta":
                    events.append({"type": "thinking_delta", "delta": delta.get("thinking") or ""})
                elif kind == "text_delta":
                    events.append({"type": "text_delta", "delta": delta.get("text") or ""})
                elif kind == "input_json_delta":
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": value.get("index", 0),
                            "id": None,
                            "name": None,
                            "argumentsDelta": delta.get("partial_json") or "",
                        }
                    )
                elif kind == "signature_delta":
                    events.append(
                        {
                            "type": "thinking_delta",
                            "delta": "",
                            "signature": delta.get("signature") or "",
                        }
                    )
            elif name == "message_delta":
                usage = value.get("usage")
                if usage:
                    events.append({"type": "usage", "usage": _anthropic_stream_usage(usage)})
                if _get(value, "delta", "stop_reason"):
                    events.append(
                        {"type": "message_end", "finishReason": value["delta"]["stop_reason"]}
                    )
                    ended = True
            elif name == "message_stop":
                if not ended:
                    ended = True
                    events.append({"type": "message_end", "finishReason": None})

        elif protocol in ("google_gemini", "google_vertex_ai"):
            candidate = _get(value, "candidates", 0) or {}
            for part in _get(candidate, "content", "parts") or []:
                signature = part.get("thoughtSignature")
                if isinstance(part.get("text"), str) and part["text"]:
                    start(None)
                    entry = {
                        "type": "thinking_delta" if part.get("thought") is True else "text_delta",
                        "delta": part["text"],
                    }
                    if signature:
                        entry["signature"] = signature
                    events.append(entry)
                elif part.get("functionCall"):
                    start(None)
                    call = part["functionCall"]
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": tool_index,
                            "id": call.get("id"),
                            "name": call.get("name"),
                            "argumentsDelta": _json.dumps(call.get("args") or {}, separators=(",", ":")),
                        }
                    )
                    tool_index += 1
            if candidate.get("finishReason"):
                end(candidate["finishReason"])
            usage = value.get("usageMetadata") or {}
            if usage:
                events.append(
                    {
                        "type": "usage",
                        "usage": {
                            "inputTokens": usage.get("promptTokenCount", 0),
                            "outputTokens": usage.get("candidatesTokenCount", 0),
                            "totalTokens": usage.get("totalTokenCount"),
                            "reasoningTokens": _opt_int(usage.get("thoughtsTokenCount")),
                            "cacheReadTokens": _opt_int(usage.get("cachedContentTokenCount")),
                            "cacheWriteTokens": None,
                        },
                    }
                )

        elif protocol == "aws_bedrock":
            # The frame data is already unwrapped above; dispatch on the
            # event name from the wire frame, not on a key that no longer exists.
            if name == "contentBlockDelta" and isinstance(value, dict):
                block = value
                delta = block.get("delta") or {}
                if isinstance(delta.get("text"), str) and delta["text"]:
                    start(None)
                    events.append({"type": "text_delta", "delta": delta["text"]})
                if isinstance(delta.get("reasoningContent"), dict):
                    reasoning = delta["reasoningContent"]
                    if reasoning.get("text"):
                        events.append({"type": "thinking_delta", "delta": reasoning["text"]})
                    if reasoning.get("signature"):
                        events.append(
                            {"type": "thinking_delta", "delta": "", "signature": reasoning["signature"]}
                        )
                if isinstance(delta.get("toolUse"), dict) and delta["toolUse"].get("input"):
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": block.get("contentBlockIndex", 0),
                            "id": None,
                            "name": None,
                            "argumentsDelta": delta["toolUse"]["input"],
                        }
                    )
            elif name == "contentBlockStart" and isinstance(value, dict):
                block = value
                start_info = _get(block, "start", "toolUse") or {}
                if start_info:
                    start(None)
                    events.append(
                        {
                            "type": "tool_call_delta",
                            "index": block.get("contentBlockIndex", 0),
                            "id": start_info.get("toolUseId"),
                            "name": start_info.get("name"),
                            "argumentsDelta": "",
                        }
                    )
            elif name == "messageStop" and isinstance(value, dict):
                end(value.get("stopReason"))
            elif name == "metadata" and isinstance(value, dict):
                usage = value.get("usage") or {}
                if usage:
                    events.append(
                        {
                            "type": "usage",
                            "usage": {
                                "inputTokens": usage.get("inputTokens", 0),
                                "outputTokens": usage.get("outputTokens", 0),
                                "totalTokens": usage.get("totalTokens"),
                                "reasoningTokens": None,
                                "cacheReadTokens": _opt_int(usage.get("cacheReadInputTokens")),
                                "cacheWriteTokens": _opt_int(usage.get("cacheWriteInputTokens")),
                            },
                        }
                    )

        elif protocol == "ollama":
            message = (value or {}).get("message") or {}
            if message.get("thinking"):
                start(None)
                events.append({"type": "thinking_delta", "delta": message["thinking"]})
            if message.get("content"):
                start(None)
                events.append({"type": "text_delta", "delta": message["content"]})
            for position, call in enumerate(message.get("tool_calls") or []):
                function = call.get("function") or {}
                start(None)
                events.append(
                    {
                        "type": "tool_call_delta",
                        "index": function.get("index", position),
                        "id": call.get("id") or f"ollama-call:{function.get('index', position)}:{function.get('name', '')}",
                        "name": function.get("name"),
                        "argumentsDelta": _json.dumps(function.get("arguments") or {}, separators=(",", ":")),
                    }
                )
            if value.get("done") is True:
                input_tokens = value.get("prompt_eval_count", 0)
                output_tokens = value.get("eval_count", 0)
                events.append(
                    {
                        "type": "usage",
                        "usage": {
                            "inputTokens": input_tokens,
                            "outputTokens": output_tokens,
                            "totalTokens": input_tokens + output_tokens,
                            "reasoningTokens": None,
                            "cacheReadTokens": None,
                            "cacheWriteTokens": None,
                        },
                    }
                )
                end(value.get("done_reason"))

        elif protocol == "cohere":
            if name == "message-start":
                start(value.get("id"))
            elif name == "content-delta":
                content = _get(value, "delta", "message", "content") or {}
                if content.get("text"):
                    start(None)
                    events.append({"type": "text_delta", "delta": content["text"]})
                if content.get("thinking"):
                    events.append({"type": "thinking_delta", "delta": content["thinking"]})
            elif name == "tool-call-start":
                call = _get(value, "delta", "message", "tool_calls")
                if isinstance(call, list):
                    call = call[0] if call else {}
                call = call or {}
                events.append(
                    {
                        "type": "tool_call_delta",
                        "index": value.get("index", 0),
                        "id": call.get("id"),
                        "name": _get(call, "function", "name"),
                        "argumentsDelta": "",
                    }
                )
            elif name == "tool-call-delta":
                events.append(
                    {
                        "type": "tool_call_delta",
                        "index": value.get("index", 0),
                        "id": None,
                        "name": None,
                        "argumentsDelta": _get(value, "delta", "message", "tool_calls", "function", "arguments") or "",
                    }
                )
            elif name == "message-end":
                usage = _get(value, "delta", "usage", "tokens") or {}
                if usage:
                    input_tokens = usage.get("input_tokens", 0)
                    output_tokens = usage.get("output_tokens", 0)
                    events.append(
                        {
                            "type": "usage",
                            "usage": {
                                "inputTokens": input_tokens,
                                "outputTokens": output_tokens,
                                "totalTokens": input_tokens + output_tokens,
                                "reasoningTokens": None,
                                "cacheReadTokens": None,
                                "cacheWriteTokens": None,
                            },
                        }
                    )
                end(_get(value, "delta", "finish_reason"))

    if not ended:
        if terminal:
            events.append({"type": "message_end", "finishReason": None})
        else:
            # specs/lmp-v1.md: a body that ends without the protocol's terminal
            # frame was cut short and must never read as a completed answer.
            events.append(
                {
                    "type": "error",
                    "code": "truncated_stream",
                    "message": protocol + " stream ended without a terminal frame",
                }
            )
    return events


def _anthropic_stream_usage(usage):
    """Anthropic splits counters across message_start and message_delta."""
    return {
        "inputTokens": usage.get("input_tokens", 0),
        "outputTokens": usage.get("output_tokens", 0),
        "totalTokens": usage.get("total_tokens"),
        "reasoningTokens": None,
        "cacheReadTokens": _opt_int(usage.get("cache_read_input_tokens")),
        "cacheWriteTokens": _opt_int(usage.get("cache_creation_input_tokens")),
    }


def summarize_stream(events):
    """Fold an LMP stream into the comparable shape the SDK tests assert on."""
    text = ""
    thinking = ""
    tool_calls = {}
    order = []
    signatures = []
    finish = None
    usage = None
    message_id = None

    for event in events:
        kind = event.get("type")
        if kind == "message_start":
            message_id = event.get("id")
        elif kind == "text_delta":
            text += event.get("delta") or ""
            if event.get("signature"):
                signatures.append(["text", event["signature"]])
        elif kind == "thinking_delta":
            thinking += event.get("delta") or ""
            if event.get("signature"):
                signatures.append(["thinking", event["signature"]])
        elif kind == "tool_call_delta":
            index = event.get("index", 0)
            if index not in tool_calls:
                tool_calls[index] = {"index": index, "id": None, "name": None, "arguments": ""}
                order.append(index)
            call = tool_calls[index]
            if event.get("id"):
                call["id"] = event["id"]
            if event.get("name"):
                call["name"] = event["name"]
            call["arguments"] += event.get("argumentsDelta") or ""
            if event.get("signature"):
                signatures.append(["tool_call", event["signature"]])
        elif kind == "usage":
            usage = _merge_usage(usage, event.get("usage") or {})
        elif kind == "message_end":
            finish = event.get("finishReason")

    parsed = []
    for index in order:
        call = dict(tool_calls[index])
        arguments = call["arguments"]
        call["arguments"] = _parse_arguments(arguments) if arguments else {}
        parsed.append(call)

    if usage is not None and usage.get("totalTokens") is None:
        usage["totalTokens"] = usage["inputTokens"] + usage["outputTokens"]

    return {
        "id": message_id,
        "text": text,
        "thinking": thinking,
        "toolCalls": parsed,
        "signatures": signatures,
        "finishReason": finish,
        "usage": usage,
    }


def _merge_usage(current, update):
    if current is None:
        current = {
            "inputTokens": 0,
            "outputTokens": 0,
            "totalTokens": None,
            "reasoningTokens": None,
            "cacheReadTokens": None,
            "cacheWriteTokens": None,
        }
    for key in ("inputTokens", "outputTokens"):
        if update.get(key):
            current[key] = update[key]
    for key in ("totalTokens", "reasoningTokens", "cacheReadTokens", "cacheWriteTokens"):
        if update.get(key) is not None:
            current[key] = update[key]
    # totalTokens is left as None when no frame carries it; the caller fills in
    # the input+output fallback only after every frame has been folded, so a
    # prompt-only message_start cannot freeze the total at the prompt count.
    return current


STREAM_REFERENCES = {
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


def normalize_stream(protocol, frames):
    if protocol not in STREAM_REFERENCES:
        raise NotImplementedError("no independent stream reference for " + protocol)
    return stream_events(protocol, frames)
