// Distribution consumer for the published TypeScript package.
//
// Installed into an empty project and driven through the public entry points
// only. Every check prints PASS or FAIL; the runner fails if any line is
// missing or failing.

import { readFileSync } from "node:fs";

import { decodeCatalog } from "@lingxifox/model-sdk";
import { NativeClient } from "@lingxifox/model-sdk/native";
import { ProviderRegistry } from "@lingxifox/model-sdk/registry";
import { UnifiedClient } from "@lingxifox/model-sdk/unified";

const upstream = process.env.LINGXI_CONSUMER_UPSTREAM ?? "";
const catalogPath = process.env.LINGXI_CONSUMER_CATALOG ?? "";
const registryPath = process.env.LINGXI_CONSUMER_REGISTRY ?? "";
const results = [];

function check(name, ok, detail) {
  results.push({ name, ok: Boolean(ok), detail: detail ?? null });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : ": " + (detail ?? "")}`);
}

const request = {
  model: "claude-opus-5-5",
  messages: [{ role: "user", content: [{ type: "text", text: "hello" }] }],
  maxTokens: 64,
};

const native = new NativeClient();
const unified = new UnifiedClient(native);

try {
  const catalog = decodeCatalog(readFileSync(catalogPath, "utf8"));
  const found = catalog.model("prov10/gpt-5");
  check(
    "catalog",
    catalog.totalModels === 5 && found?.qualifiedID === "prov10/gpt-5",
    `models=${catalog.totalModels} found=${found?.qualifiedID}`,
  );
} catch (error) {
  check("catalog", false, String(error));
}

try {
  const registry = ProviderRegistry.fromJSON(readFileSync(registryPath, "utf8"));
  const resolved = registry.resolveEndpoint("anthropic", "anthropic_messages");
  check(
    "registry",
    registry.size >= 300 && resolved.baseURL.startsWith("https://"),
    `providers=${registry.size} base=${resolved.baseURL}`,
  );
} catch (error) {
  check("registry", false, String(error));
}

let nativeBody = null;
try {
  nativeBody = await native.anthropicMessages(
    { baseURL: upstream, apiKey: "consumer-key" },
    { model: request.model, messages: [{ role: "user", content: "hello" }], max_tokens: 64 },
  );
  check(
    "native",
    Array.isArray(nativeBody?.content) && nativeBody.content.length > 0,
    `content=${JSON.stringify(nativeBody?.content)?.slice(0, 120)}`,
  );
} catch (error) {
  check("native", false, String(error));
}

let unifiedResponse = null;
try {
  unifiedResponse = await unified.complete("anthropic_messages", upstream, "consumer-key", request);
  check(
    "unified",
    Array.isArray(unifiedResponse?.content) && unifiedResponse.content.length > 0,
    `content=${JSON.stringify(unifiedResponse?.content)?.slice(0, 120)}`,
  );
} catch (error) {
  check("unified", false, String(error));
}

try {
  const events = [];
  for await (const event of unified.streamEach("anthropic_messages", upstream, "consumer-key", request)) {
    events.push(event);
  }
  const last = events[events.length - 1];
  check(
    "stream",
    events.length > 1 && last?.type === "message_end",
    `events=${events.length} last=${last?.type}`,
  );
} catch (error) {
  check("stream", false, String(error));
}

try {
  const call = (unifiedResponse?.content ?? []).find((block) => block.type === "tool_call");
  check(
    "tool_call",
    Boolean(call?.id) && Boolean(call?.name) && call?.arguments !== undefined,
    `call=${JSON.stringify(call)?.slice(0, 160)}`,
  );
} catch (error) {
  check("tool_call", false, String(error));
}

try {
  // A closed port must surface as an error, never as an empty success.
  await native.anthropicMessages(
    { baseURL: "http://127.0.0.1:1", apiKey: "consumer-key" },
    { model: request.model, messages: [{ role: "user", content: "hello" }] },
  );
  check("error", false, "a refused connection produced no error");
} catch (error) {
  check("error", true, null);
}

try {
  let seen = 0;
  for await (const event of unified.streamEach("anthropic_messages", upstream, "consumer-key", request)) {
    seen += 1;
    if (seen >= 1) break; // leaving the generator cancels the underlying reader
  }
  check("cancel", seen >= 1, `events=${seen}`);
} catch (error) {
  check("cancel", false, String(error));
}

const failed = results.filter((item) => !item.ok);
if (failed.length > 0) {
  console.error(`consumer FAILED: ${failed.length} of ${results.length} checks`);
  process.exit(1);
}
console.log(`consumer passed: ${results.length} checks`);