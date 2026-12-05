// Minimal agent consumer for the candidate SDK.
//
// Runs a real multi-turn agent loop against a replay upstream: user message,
// model request, streamed response, tool call, tool result, follow-up request,
// final response. Each turn is built from the stream itself - the agent never
// issues a second request to learn what the model said, and it never hardcodes
// a response.
//
//   node agent.mjs
//
// Environment: LINGXI_CONSUMER_UPSTREAM, LINGXI_CONSUMER_CATALOG,
// LINGXI_AGENT_PROTOCOL, LINGXI_AGENT_MODEL, LINGXI_AGENT_EXPECT (tools|final).

import { readFileSync } from "node:fs";

import { decodeCatalog } from "@lingxifox/model-sdk";
import { UnifiedClient } from "@lingxifox/model-sdk/unified";

const upstream = process.env.LINGXI_CONSUMER_UPSTREAM ?? "";
const catalogPath = process.env.LINGXI_CONSUMER_CATALOG ?? "";
const protocol = process.env.LINGXI_AGENT_PROTOCOL ?? "anthropic_messages";
const model = process.env.LINGXI_AGENT_MODEL ?? "claude-opus-5-5";
const expect = process.env.LINGXI_AGENT_EXPECT ?? "tools";
const maxTurns = 4;

// The agent's own tool. Executing it is the point: the loop feeds a real result
// back instead of replaying a canned answer.
const tools = [
  {
    name: "read_catalog_summary",
    description: "Summarize the bundled model catalog.",
    parameters: { type: "object", properties: {}, additionalProperties: false },
  },
];

function runTool(name) {
  if (name !== "read_catalog_summary") return { error: "unknown tool " + name };
  const catalog = decodeCatalog(readFileSync(catalogPath, "utf8"));
  return {
    providers: catalog.sortedProviders().map((provider) => provider.id),
    models: catalog.totalModels,
  };
}

const unified = new UnifiedClient();
const messages = [
  { role: "user", content: [{ type: "text", text: "Summarize the catalog, then answer." }] },
];

let turns = 0;
let streamedEvents = 0;
let toolCallsSeen = 0;
let finalText = "";

while (turns < maxTurns) {
  turns += 1;
  const request = { model, messages, tools, maxTokens: 256 };

  let text = "";
  const calls = new Map();
  for await (const event of unified.streamEach(protocol, upstream, "agent-key", request)) {
    streamedEvents += 1;
    if (event.type === "text_delta") text += event.delta;
    if (event.type === "tool_call_delta") {
      const index = event.index ?? 0;
      const call = calls.get(index) ?? { id: "", name: "", arguments: "" };
      if (event.id !== undefined) call.id = event.id;
      if (event.name !== undefined) call.name = event.name;
      call.arguments += event.argumentsDelta ?? "";
      calls.set(index, call);
    }
  }

  const blocks = [];
  if (text.length > 0) blocks.push({ type: "text", text });
  for (const call of calls.values()) {
    let parsed = {};
    try {
      parsed = call.arguments === "" ? {} : JSON.parse(call.arguments);
    } catch {
      parsed = {};
    }
    blocks.push({ type: "tool_call", id: call.id, name: call.name, arguments: parsed });
  }

  if (calls.size === 0) {
    finalText = text;
    break;
  }

  toolCallsSeen += calls.size;
  messages.push({ role: "assistant", content: blocks });
  messages.push({
    role: "tool",
    content: [...calls.values()].map((call) => ({
      type: "tool_result",
      toolCallId: call.id,
      content: JSON.stringify(runTool(call.name)),
    })),
  });
}

// No recorded session on this host contains both a tool roundtrip and a
// text-only final turn, so the two shapes are asserted separately against two
// upstreams; LINGXI_AGENT_EXPECT selects which one this run must demonstrate.
const ok =
  expect === "final"
    ? turns >= 1 && finalText.length > 0 && toolCallsSeen === 0
    : turns >= 2 && toolCallsSeen >= 1 && streamedEvents > 1;

console.log(
  JSON.stringify({ expect, turns, toolCallsSeen, streamedEvents, finalTextLength: finalText.length, ok }, null, 1),
);
if (!ok) {
  console.error("agent loop FAILED");
  process.exit(1);
}
console.log("agent loop passed");
