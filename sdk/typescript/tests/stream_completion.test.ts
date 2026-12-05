import assert from "node:assert/strict";
import test from "node:test";

import type { NativeProtocol } from "../src/native/index.ts";
import { StreamNormalizer } from "../src/unified/adapters.ts";
import type { LmpStreamEvent } from "../src/unified/types.ts";

// Stream completion semantics, shared with core/tests/stream_completion.rs and
// sdk/go/unified/stream_completion_test.go. Every supported protocol must
// distinguish a completed stream from a body that simply ended.

interface Frame {
  event?: string;
  data: string;
}

function frame(event: string | undefined, data: string): Frame {
  return event === undefined ? { data } : { event, data };
}

function normalizeAll(protocol: NativeProtocol, frames: Frame[]): LmpStreamEvent[] {
  const normalizer = new StreamNormalizer(protocol);
  const events: LmpStreamEvent[] = [];
  for (const item of frames) {
    events.push(...normalizer.push(item as never));
  }
  events.push(...normalizer.finish());
  return events;
}

function hasMessageEnd(events: LmpStreamEvent[]): boolean {
  return events.some((event) => event.type === "message_end");
}

function terminalError(events: LmpStreamEvent[]): { code: string; message: string } | undefined {
  return events.find((event) => event.type === "error") as
    | { code: string; message: string }
    | undefined;
}

test("a truncated stream is never a clean end", () => {
  const cases: Array<[NativeProtocol, Frame[]]> = [
    ["openai_chat_completions", [frame(undefined, `{"choices":[{"delta":{"content":"partial"}}]}`)]],
    ["azure_openai", [frame(undefined, `{"choices":[{"delta":{"content":"partial"}}]}`)]],
    [
      "openai_responses",
      [frame("response.output_text.delta", `{"type":"response.output_text.delta","delta":"partial"}`)],
    ],
    [
      "anthropic_messages",
      [
        frame("message_start", `{"type":"message_start","message":{"id":"m1"}}`),
        frame(
          "content_block_delta",
          `{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"partial"}}`,
        ),
      ],
    ],
    ["google_gemini", [frame(undefined, `{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}`)]],
    ["google_vertex_ai", [frame(undefined, `{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}`)]],
    [
      "aws_bedrock",
      [frame("contentBlockDelta", `{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"partial"}}}`)],
    ],
    ["ollama", [frame(undefined, `{"message":{"content":"partial"},"done":false}`)]],
    ["cohere", [frame("content-delta", `{"delta":{"message":{"content":{"text":"partial"}}}}`)]],
  ];

  for (const [protocol, frames] of cases) {
    const events = normalizeAll(protocol, frames);
    assert.equal(hasMessageEnd(events), false, `${protocol} must not end cleanly: ${JSON.stringify(events)}`);
    const failure = terminalError(events);
    assert.ok(failure !== undefined, `${protocol} expected a terminal error`);
    assert.equal(failure.code, "truncated_stream", protocol);
  }
});

test("protocol terminal frames end cleanly", () => {
  const cases: Array<[NativeProtocol, Frame[]]> = [
    ["openai_chat_completions", [frame(undefined, `{"choices":[{"delta":{},"finish_reason":"stop"}]}`)]],
    [
      "openai_responses",
      [frame("response.completed", `{"type":"response.completed","response":{"id":"r1","status":"completed"}}`)],
    ],
    [
      "anthropic_messages",
      [
        frame("message_delta", `{"type":"message_delta","delta":{"stop_reason":"end_turn"}}`),
        frame("message_stop", `{"type":"message_stop"}`),
      ],
    ],
    ["google_gemini", [frame(undefined, `{"candidates":[{"content":{"parts":[]},"finishReason":"STOP"}]}`)]],
    ["aws_bedrock", [frame("messageStop", `{"messageStop":{"stopReason":"end_turn"}}`)]],
    ["ollama", [frame(undefined, `{"message":{"content":"hi"},"done":true,"done_reason":"stop"}`)]],
    ["cohere", [frame("message-end", `{"delta":{"finish_reason":"COMPLETE"}}`)]],
  ];

  for (const [protocol, frames] of cases) {
    const events = normalizeAll(protocol, frames);
    assert.equal(hasMessageEnd(events), true, `${protocol} must end cleanly: ${JSON.stringify(events)}`);
    assert.equal(terminalError(events), undefined, protocol);
  }
});

test("the OpenAI [DONE] sentinel counts as completion", () => {
  for (const protocol of ["openai_chat_completions", "azure_openai"] as NativeProtocol[]) {
    const events = normalizeAll(protocol, [
      frame(undefined, `{"choices":[{"delta":{"content":"hi"}}]}`),
      frame(undefined, "[DONE]"),
    ]);
    assert.equal(hasMessageEnd(events), true, `${protocol}: ${JSON.stringify(events)}`);
    assert.equal(terminalError(events), undefined);
  }
});

test("Bedrock usage after messageStop is still delivered", () => {
  const events = normalizeAll("aws_bedrock", [
    frame("contentBlockDelta", `{"contentBlockDelta":{"contentBlockIndex":0,"delta":{"text":"hi"}}}`),
    frame("messageStop", `{"messageStop":{"stopReason":"end_turn"}}`),
    frame("metadata", `{"metadata":{"usage":{"inputTokens":11,"outputTokens":7,"totalTokens":18}}}`),
  ]);
  const usageAt = events.findIndex((event) => event.type === "usage");
  const endAt = events.findIndex((event) => event.type === "message_end");
  assert.ok(usageAt >= 0, "Bedrock metadata usage must reach LMP");
  const usage = events[usageAt] as { usage: { inputTokens: number; outputTokens: number; totalTokens: number } };
  assert.equal(usage.usage.inputTokens, 11);
  assert.equal(usage.usage.outputTokens, 7);
  assert.equal(usage.usage.totalTokens, 18);
  assert.ok(endAt >= 0 && endAt < usageAt, "message_end must precede the trailing usage frame");
});

test("an explicitly reported all-zero usage is not suppressed", () => {
  const events = normalizeAll("openai_chat_completions", [
    frame(undefined, `{"choices":[{"delta":{"content":"a"}}]}`),
    frame(
      undefined,
      `{"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":0,"completion_tokens":0}}`,
    ),
  ]);
  assert.ok(
    events.some((event) => event.type === "usage"),
    `an explicit zero usage must still be emitted: ${JSON.stringify(events)}`,
  );
});

test("unknown events and provider extension fields are tolerated", () => {
  const events = normalizeAll("openai_chat_completions", [
    frame("provider.custom_event", `{"anything":{"nested":true}}`),
    frame(undefined, `{"choices":[{"delta":{"content":"hi","vendor_extra":1}}],"future_field":[1,2,3]}`),
    frame(undefined, `{"choices":[{"delta":{},"finish_reason":"stop"}]}`),
  ]);
  const text = events
    .filter((event) => event.type === "text_delta")
    .map((event) => (event as { delta: string }).delta)
    .join("");
  assert.equal(text, "hi");
  assert.equal(hasMessageEnd(events), true);
});

test("streamed tool arguments keep their call id", () => {
  const events = normalizeAll("anthropic_messages", [
    frame(
      "content_block_start",
      `{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"call_1","name":"lookup","input":{}}}`,
    ),
    frame(
      "content_block_delta",
      `{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"city\\":"}}`,
    ),
    frame(
      "content_block_delta",
      `{"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"\\"Tokyo\\"}"}}`,
    ),
    frame("message_delta", `{"type":"message_delta","delta":{"stop_reason":"tool_use"}}`),
    frame("message_stop", `{"type":"message_stop"}`),
  ]);
  let id = "";
  let name = "";
  let args = "";
  for (const event of events) {
    if (event.type !== "tool_call_delta") continue;
    if (event.id !== undefined) id = event.id;
    if (event.name !== undefined) name = event.name;
    args += event.argumentsDelta ?? "";
  }
  assert.equal(id, "call_1");
  assert.equal(name, "lookup");
  assert.deepEqual(JSON.parse(args), { city: "Tokyo" });
});