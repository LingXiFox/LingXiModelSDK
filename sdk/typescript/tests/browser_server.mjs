// Loopback origin shared by the browser checks: it serves the built SDK, the
// repository's conformance fixtures and the native-protocol mocks the harness
// drives, so a browser run exercises the same data the Node suites use.

import { existsSync, readFileSync, statSync } from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const root = path.resolve(here, "../../..");
export const dist = path.resolve(here, "../dist");

const contentTypes = {
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".sse": "text/event-stream; charset=utf-8",
  ".html": "text/html; charset=utf-8",
};

// Loopback answers for the native clients: a JSON completion, an SSE stream and
// an Anthropic response. They replay the repository fixtures verbatim.
const mocks = {
  "/mock/v1/chat/completions": { type: "json", fixture: "openai_chat_response.json" },
  "/mock/v1/responses": { type: "json", fixture: "openai_responses_response.json" },
  "/mock/v1/messages": { type: "json", fixture: "anthropic_messages_response.json" },
  "/mock/v1beta/models/gemini-pro:streamGenerateContent": {
    type: "sse",
    fixture: "google_gemini_stream.sse",
  },
};

function serveFile(response, filePath) {
  const type = contentTypes[path.extname(filePath)] ?? "application/octet-stream";
  response.writeHead(200, { "Content-Type": type });
  response.end(readFileSync(filePath));
}

export function requireDist() {
  if (!existsSync(path.join(dist, "unified", "index.js"))) {
    console.error("browser check FAILED: dist/ is missing; run `npm run build` first");
    process.exit(1);
  }
}

export async function startServer() {
  requireDist();
  const server = http.createServer((request, response) => {
    const url = new URL(request.url ?? "/", "http://127.0.0.1");
    if (url.pathname === "/harness.html") {
      serveFile(response, path.join(here, "browser_harness.html"));
      return;
    }
    if (url.pathname.startsWith("/dist/")) {
      const file = path.join(dist, url.pathname.slice("/dist/".length));
      if (existsSync(file) && statSync(file).isFile()) {
        serveFile(response, file);
        return;
      }
    }
    if (url.pathname.startsWith("/fixtures/")) {
      const file = path.join(root, "conformance", url.pathname.slice("/fixtures/".length));
      if (existsSync(file) && statSync(file).isFile()) {
        serveFile(response, file);
        return;
      }
    }
    const mock = mocks[url.pathname];
    if (mock) {
      const fixture = readFileSync(path.join(root, "conformance", "native", mock.fixture));
      if (mock.type === "sse") {
        response.writeHead(200, { "Content-Type": "text/event-stream" });
        response.end(fixture);
        return;
      }
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(fixture);
      return;
    }
    response.writeHead(404, { "Content-Type": "application/json" });
    response.end('{"error":"not_found"}');
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    origin: `http://127.0.0.1:${server.address().port}`,
    close: () => server.close(),
  };
}

export function reportChecks(checks, label) {
  for (const check of checks) {
    console.log(`${check.ok ? "PASS" : "FAIL"} ${check.name}${check.ok ? "" : ": " + check.detail}`);
  }
  const failed = checks.filter((check) => !check.ok);
  if (failed.length > 0) {
    console.error(`browser check FAILED: ${failed.length} of ${checks.length} checks`);
    process.exit(1);
  }
  console.log(`browser check passed: ${checks.length} checks ${label}`);
}