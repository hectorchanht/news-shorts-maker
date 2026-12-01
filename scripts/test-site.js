// Seam test for the Translate America site served by the Worker.
// Run: `node scripts/test-site.js` (no deps). Fails if the landing page,
// its icon links, any icon route, the manifest, or src/icons.js freshness breaks.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import worker from "../src/index.js";
import { ICON_FILES, render } from "./gen-icons.js";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const get = (p) => worker.fetch(new Request("https://translateamerica.hectorchan.com" + p), {});

assert.equal(fs.readFileSync(path.join(root, "src/icons.js"), "utf8"), render(),
  "src/icons.js is stale: run node scripts/gen-icons.js");

const home = await get("/");
assert.equal(home.status, 200);
assert.match(home.headers.get("content-type"), /text\/html/);
const html = await home.text();
assert.match(html, /<title>譯美國 · Translate America/, "landing page must be served at /");
for (const href of ["/favicon.ico", "/favicon.svg", "/apple-touch-icon.png", "/site.webmanifest"])
  assert.ok(html.includes(`href="${href}"`), `landing page must link ${href}`);

for (const [route, [file, type]] of Object.entries(ICON_FILES)) {
  const r = await get(route);
  assert.equal(r.status, 200, route);
  assert.equal(r.headers.get("content-type"), type, route);
  const body = Buffer.from(await r.arrayBuffer());
  assert.ok(body.equals(fs.readFileSync(path.join(root, "icons", file))), `${route} bytes match icons/${file}`);
}

const man = await get("/site.webmanifest");
assert.equal(man.status, 200);
const m = await man.json();
for (const i of m.icons) assert.equal((await get(i.src)).status, 200, `manifest icon ${i.src}`);

assert.equal((await get("/health")).status, 200);
assert.equal((await get("/nope")).status, 404);
console.log("site ok");
