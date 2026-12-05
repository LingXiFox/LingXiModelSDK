// Browser engine matrix: runs the same harness in Chromium, Firefox and WebKit.
//
// The harness imports the built SDK and exercises the Catalog, Native Provider
// and Unified Provider public entry points, so a pass means the published
// bundle works in that engine. WebKit here is Playwright's WebKit build, which
// is recorded separately from a native Safari run.
//
//   npm run build && node tests/browser_matrix.mjs --engine firefox
//
// Playwright is not a package dependency: install it in CI with
// `npm i --no-save playwright && npx playwright install <engine>`.

import { existsSync } from "node:fs";
import path from "node:path";

import { reportChecks, startServer } from "./browser_server.mjs";

const args = process.argv.slice(2);
const engineIndex = args.indexOf("--engine");
const engine = engineIndex >= 0 ? args[engineIndex + 1] : "chromium";
if (!["chromium", "firefox", "webkit"].includes(engine)) {
  console.error(`browser matrix FAILED: unknown engine ${engine}`);
  process.exit(1);
}

let launcher;
try {
  const playwright = await import("playwright");
  launcher = playwright[engine];
} catch {
  console.error(
    "browser matrix FAILED: playwright is not installed; run `npm i --no-save playwright` " +
      "and `npx playwright install " + engine + "`",
  );
  process.exit(1);
}
if (typeof launcher?.launch !== "function") {
  console.error(`browser matrix FAILED: playwright has no ${engine} launcher`);
  process.exit(1);
}
const { origin, close } = await startServer();

let browser;
try {
  browser = await launcher.launch({ headless: true });
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.goto(`${origin}/harness.html`, { waitUntil: "load" });
  await page.waitForFunction(
    () => {
      const node = document.querySelector("pre#result");
      return node !== null && node.textContent !== null && node.textContent !== "running";
    },
    undefined,
    { timeout: 60_000 },
  );
  const text = await page.textContent("pre#result");
  let checks;
  try {
    checks = JSON.parse(text ?? "");
  } catch {
    console.error(`browser matrix FAILED: unreadable result in ${engine}`);
    console.error((text ?? "").slice(0, 800));
    close();
    process.exit(1);
  }
  if (errors.length > 0) {
    for (const check of checks) check.ok = false;
    checks.push({ name: "no page errors", ok: false, detail: errors.join(" | ").slice(0, 400) });
  } else {
    checks.push({ name: "no page errors", ok: true, detail: null });
  }
  const version = browser.version();
  close();
  reportChecks(checks, `running ${engine} ${version}`);
} catch (error) {
  if (browser) await browser.close();
  close();
  console.error(`browser matrix FAILED in ${engine}: ${error}`);
  process.exit(1);
}