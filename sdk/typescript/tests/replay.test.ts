import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import type { NativeProtocol } from "../src/native/index.ts";
import {
  StreamNormalizer,
  normalizeResponse,
  translateRequest,
} from "../src/unified/adapters.ts";
import type {
  LmpContentBlock,
  LmpRequest,
  LmpResponse,
  LmpStreamEvent,
  LmpUsage,
} from "../src/unified/types.ts";

// conformance/replay is shared by every SDK. The expectations inside it come
// from an independent Python reference model, never from this implementation,
// so a pass here means the TypeScript adapters agree with the spec-derived
// oracle rather than with themselves.

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const replayDir = path.join(rootDir, "conformance/replay");

interface ReplayTurn {
  index: number;
  request: string;
  response: string;
  streamFrames?: string;
}

interface ReplayEntry {
  id: string;
  protocol: NativeProtocol;
  stream: boolean;
  files: { turns: ReplayTurn[]; expectations: string };
}

function loadJson(...segments: string[]): any {
  return JSON.parse(fs.readFileSync(path.join(replayDir, ...segments), "utf8"));
}

function loadAbsolute(file: string): any {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

const index: { entries: ReplayEntry[] } = loadJson("index.json");

function subsetMismatch(expected: unknown, actual: unknown, at: string, problems: string[]): void {
  if (Array.isArray(expected)) {
    if (!Array.isArray(actual)) {
      problems.push(`${at}: expected array, got ${typeof actual}`);
      return;
    }
    if (actual.length < expected.length) {
      problems.push(`${at}: expected at least ${expected.length} items, got ${actual.length}`);
    }
    expected.forEach((value, i) => {
      if (i < actual.length) subsetMismatch(value, actual[i], `${at}[${i}]`, problems);
    });
    return;
  }
  if (expected !== null && typeof expected === "object") {
    if (actual === null || typeof actual !== "object" || Array.isArray(actual)) {
      problems.push(`${at}: expected object, got ${JSON.stringify(actual)}`);
      return;
    }
    for (const [key, value] of Object.entries(expected as Record<string, unknown>)) {
      const record = actual as Record<string, unknown>;
      if (!(key in record)) {
        problems.push(`${at}.${key}: missing`);
        continue;
      }
      subsetMismatch(value, record[key], `${at}.${key}`, problems);
    }
    return;
  }
  if (expected !== actual) {
    problems.push(`${at}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function assertSubset(expected: unknown, actual: unknown, context: string): void {
  const problems: string[] = [];
  subsetMismatch(expected, actual, "$", problems);
  assert.deepEqual(problems, [], `${context}:\n  ${problems.join("\n  ")}`);
}

function optional(value: string | undefined): string | null {
  return value === undefined || value === "" ? null : value;
}

function comparableContent(blocks: readonly LmpContentBlock[]): unknown[] {
  return blocks.map((block) => {
    const entry: Record<string, unknown> = { type: block.type };
    switch (block.type) {
      case "text":
        entry.text = block.text;
        break;
      case "thinking":
        entry.thinking = block.thinking;
        break;
      case "tool_call":
        entry.id = block.id;
        entry.name = block.name;
        entry.arguments = block.arguments;
        break;
      case "tool_result":
        entry.toolCallId = block.toolCallId ?? block.toolCallID ?? "";
        entry.content = block.content;
        entry.isError = block.isError ?? false;
        break;
      case "image_url":
        entry.url = block.url;
        break;
      case "image_base64":
      case "audio":
        entry.mediaType = block.mediaType;
        entry.data = block.data;
        break;
    }
    if ("signature" in block && block.signature !== undefined) entry.signature = block.signature;
    return entry;
  });
}

function comparableUsage(usage: LmpUsage): Record<string, unknown> {
  return {
    inputTokens: usage.inputTokens,
    outputTokens: usage.outputTokens,
    totalTokens: usage.totalTokens,
    reasoningTokens: usage.reasoningTokens ?? null,
    cacheReadTokens: usage.cacheReadTokens ?? null,
    cacheWriteTokens: usage.cacheWriteTokens ?? null,
  };
}

function comparableResponse(response: LmpResponse): Record<string, unknown> {
  return {
    id: optional(response.id),
    model: optional(response.model),
    content: comparableContent(response.content),
    finishReason: optional(response.finishReason),
    usage: comparableUsage(response.usage),
  };
}

interface Folded {
  id: string | null;
  text: string;
  thinking: string;
  toolCalls: Array<{ index: number; id: string | null; name: string | null; arguments: unknown }>;
  signatures: Array<[string, string]>;
  finishReason: string | null;
  usage: Record<string, unknown> | null;
}

/** Mirrors reference.summarize_stream, including incremental usage merging. */
function foldStream(events: readonly LmpStreamEvent[]): Folded {
  let id: string | null = null;
  let text = "";
  let thinking = "";
  const order: number[] = [];
  const calls = new Map<number, { id: string | null; name: string | null; arguments: string }>();
  const signatures: Array<[string, string]> = [];
  let finishReason: string | null = null;
  let usage: Record<string, unknown> | null = null;

  for (const event of events) {
    switch (event.type) {
      case "message_start":
        if (event.id !== undefined) id = event.id;
        break;
      case "text_delta":
        text += event.delta;
        if (event.signature !== undefined) signatures.push(["text", event.signature]);
        break;
      case "thinking_delta":
        thinking += event.delta;
        if (event.signature !== undefined) signatures.push(["thinking", event.signature]);
        break;
      case "tool_call_delta": {
        let call = calls.get(event.index);
        if (call === undefined) {
          call = { id: null, name: null, arguments: "" };
          calls.set(event.index, call);
          order.push(event.index);
        }
        if (event.id !== undefined) call.id = event.id;
        if (event.name !== undefined) call.name = event.name;
        call.arguments += event.argumentsDelta ?? "";
        if (event.signature !== undefined) signatures.push(["tool_call", event.signature]);
        break;
      }
      case "usage": {
        if (usage === null) {
          usage = {
            inputTokens: 0,
            outputTokens: 0,
            totalTokens: null,
            reasoningTokens: null,
            cacheReadTokens: null,
            cacheWriteTokens: null,
          };
        }
        const update = event.usage as unknown as Record<string, unknown>;
        for (const key of ["inputTokens", "outputTokens"]) {
          const value = update[key];
          if (typeof value === "number" && value !== 0) usage[key] = value;
        }
        for (const key of ["totalTokens", "reasoningTokens", "cacheReadTokens", "cacheWriteTokens"]) {
          const value = update[key];
          if (value !== undefined && value !== null) usage[key] = value;
        }
        break;
      }
      case "message_end":
        finishReason = event.finishReason ?? null;
        break;
      default:
        break;
    }
  }

  const toolCalls = order.map((callIndex) => {
    const call = calls.get(callIndex)!;
    let parsed: unknown = {};
    if (call.arguments !== "") {
      try {
        const candidate: unknown = JSON.parse(call.arguments);
        parsed = candidate !== null && typeof candidate === "object" && !Array.isArray(candidate) ? candidate : {};
      } catch {
        parsed = {};
      }
    }
    return { index: callIndex, id: call.id, name: call.name, arguments: parsed };
  });

  if (usage !== null && usage.totalTokens === null) {
    usage.totalTokens = Number(usage.inputTokens ?? 0) + Number(usage.outputTokens ?? 0);
  }

  return { id, text, thinking, toolCalls, signatures, finishReason, usage };
}

function canonicalAnthropic(payload: Record<string, unknown>): Record<string, unknown> {
  const flatten = (value: unknown): unknown => {
    if (typeof value === "string") return value;
    if (!Array.isArray(value)) return value;
    const parts: string[] = [];
    for (const item of value) {
      if (typeof item === "string") {
        parts.push(item);
      } else if (item !== null && typeof item === "object") {
        const block = item as Record<string, unknown>;
        if (block.type === "text" && typeof block.text === "string") parts.push(block.text);
      }
    }
    return parts.join("\n");
  };
  const out: Record<string, unknown> = { ...payload };
  if ("system" in out) out.system = flatten(out.system);
  if (Array.isArray(out.messages)) {
    out.messages = out.messages.map((raw) => {
      const message = raw as Record<string, unknown>;
      if (!Array.isArray(message.content)) return message;
      return {
        ...message,
        content: message.content.map((rawBlock) => {
          const block = rawBlock as Record<string, unknown>;
          if (block.type !== "tool_result") return block;
          return { ...block, content: flatten(block.content) };
        }),
      };
    });
  }
  return out;
}

test("replay normalization matches the independent reference", () => {
  let checked = 0;
  for (const entry of index.entries) {
    const dir = path.join(replayDir, "corpora", entry.id);
    for (const turn of entry.files.turns) {
      const raw = loadAbsolute(path.join(dir, turn.response));
      const expected = loadAbsolute(
        path.join(dir, turn.request.replace(".request.json", ".expected.json")),
      );
      const normalized = normalizeResponse(entry.protocol, raw);
      assertSubset(
        expected.response,
        comparableResponse(normalized),
        `${entry.id} turn ${turn.index} normalization`,
      );
      checked += 1;
    }
  }
  assert.ok(checked > 0, "no responses were replayed");
});

test("replay translation matches the independent reference", () => {
  let checked = 0;
  for (const entry of index.entries) {
    const translatable = ["anthropic_messages", "openai_responses", "google_gemini", "google_vertex_ai"];
    if (!translatable.includes(entry.protocol)) continue;
    const dir = path.join(replayDir, "corpora", entry.id);
    for (const turn of entry.files.turns) {
      const lmpPath = path.join(dir, turn.request.replace(".request.json", ".lmp.json"));
      if (!fs.existsSync(lmpPath)) continue;
      const request = loadAbsolute(lmpPath) as LmpRequest;
      const translated = translateRequest(entry.protocol, request);
      const recorded = loadAbsolute(path.join(dir, turn.request));
      const expected =
        entry.protocol === "anthropic_messages" ? canonicalAnthropic(recorded) : recorded;
      const actual =
        entry.protocol === "anthropic_messages"
          ? canonicalAnthropic(translated as Record<string, unknown>)
          : translated;
      assertSubset(expected, actual, `${entry.id} turn ${turn.index} translation`);
      checked += 1;
    }
  }
  assert.ok(checked > 0, "no translated turns were replayed");
});

test("replay stream matches the independent reference", () => {
  let checked = 0;
  for (const entry of index.entries) {
    if (!entry.stream) continue;
    const dir = path.join(replayDir, "corpora", entry.id);
    const expectations = loadAbsolute(path.join(dir, entry.files.expectations));
    for (const turn of entry.files.turns) {
      const frames = loadAbsolute(path.join(dir, turn.streamFrames!)) as Array<{
        event: string | null;
        data: string;
        id: string | null;
      }>;
      const normalizer = new StreamNormalizer(entry.protocol);
      const events: LmpStreamEvent[] = [];
      for (const frame of frames) {
        events.push(
          ...normalizer.push({
            event: frame.event ?? undefined,
            data: frame.data,
            id: frame.id ?? undefined,
          }),
        );
      }
      events.push(...normalizer.finish());

      const expected = expectations.turns.find(
        (candidate: { index: number }) => candidate.index === turn.index,
      )?.expectedStream;
      assert.ok(expected !== undefined, `${entry.id}: no stream expectation for turn ${turn.index}`);
      assert.deepEqual(
        foldStream(events),
        expected,
        `${entry.id} turn ${turn.index}: reassembled stream disagrees`,
      );
      checked += 1;
    }
  }
  assert.ok(checked > 0, "no streams were replayed");
});