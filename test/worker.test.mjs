// Worker behaviour with the model and the network stubbed: OCR fallback, partial failures, the en target.
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import worker from "../src/index.js";

const realFetch = globalThis.fetch;
let fetched;
beforeEach(() => {
  fetched = [];
  globalThis.fetch = async (url) => {
    fetched.push(url);
    return new Response("img");
  };
});
afterEach(() => {
  globalThis.fetch = realFetch;
});

const CAPTION = '{"caption_zh":"譯文","image_texts_zh":["牌"],"seo_hook":"開場","seo_hashtags":["#科技"]}';
// One stub per kind of model call; a stub may throw.
const ai = ({ vision = () => "SIGN", caption = () => CAPTION, segments = () => '{"segments_zh":[]}', calls = [] } = {}) => ({
  run: async (model, { prompt }) => {
    const kind = model.includes("vision") ? "vision" : prompt.includes("segments_zh") ? "segments" : "caption";
    calls.push({ kind, prompt });
    return { response: { vision, caption, segments }[kind](prompt) };
  },
});
const send = (body, AI = ai()) =>
  worker.fetch(new Request("https://x/translate", { method: "POST", body: typeof body === "string" ? body : JSON.stringify(body) }), { AI });
const translate = async (body, AI) => (await send(body, AI)).json();

test("health answers, unknown routes are 404, a broken body is 400", async () => {
  const health = await worker.fetch(new Request("https://x/health"), {});
  assert.equal((await health.json()).ok, true);
  assert.equal((await worker.fetch(new Request("https://x/nope"), {})).status, 404);
  assert.equal((await worker.fetch(new Request("https://x/translate"), {})).status, 404);
  assert.equal((await send("{not json")).status, 400);
});

test("model output survives fences, a repeated object and braces inside strings", async () => {
  for (const raw of [
    "```json\n" + CAPTION + "\n```",
    `${CAPTION}\n\`\`\`json\n${CAPTION}\n\`\`\``,
    `Here you go: ${CAPTION} hope that helps }`,
  ]) {
    const out = await translate({ caption: "hi" }, ai({ caption: () => raw }));
    assert.deepEqual(out.warnings, []);
    assert.equal(out.caption_zh, "譯文");
  }
  const tricky = JSON.stringify({ caption_zh: '他說 "}" {', seo_hashtags: [] });
  assert.equal((await translate({ caption: "hi" }, ai({ caption: () => tricky }))).caption_zh, '他說 "}" {');
});

test("a failed caption call is reported and keeps the subtitles", async () => {
  const out = await translate(
    { caption: "hi", segments: [{ i: 0, text_en: "Hello" }] },
    ai({
      caption: () => { throw new Error("3046 timeout"); },
      segments: () => '{"segments_zh":[{"i":0,"text_zh":"你好"}]}',
    }),
  );
  assert.equal(out.caption_zh, "");
  assert.match(out.warnings.join(), /caption\/SEO failed: 3046 timeout/);
  assert.deepEqual(out.segments_zh, [{ i: 0, text_zh: "你好" }]);
});

test("one failed subtitle batch leaves the others aligned by index", async () => {
  const long = "x".repeat(150); // two of these exceed one batch
  const out = await translate(
    { segments: [0, 1, 2].map((i) => ({ i, text_en: `${i}${long}` })) },
    ai({
      segments: (prompt) => {
        const i = Number(prompt.match(/"i":(\d),"text_en"/)[1]);
        if (i === 1) throw new Error("boom");
        return JSON.stringify({ segments_zh: [{ i, text_zh: `第${i}句` }] });
      },
    }),
  );
  assert.deepEqual(out.segments_zh, [{ i: 0, text_zh: "第0句" }, { i: 1, text_zh: "" }, { i: 2, text_zh: "第2句" }]);
  assert.match(out.warnings.join(), /segments batch 2\/3 failed: boom/);
});

test("images without text are read by the vision model, four at most", async () => {
  const urls = [1, 2, 3, 4, 5].map((n) => `https://cdn/${n}.jpg`);
  const out = await translate({ caption: "hi", image_urls: urls });
  assert.deepEqual([...fetched].sort(), urls.slice(0, 4));
  assert.deepEqual(out.image_texts.map((t) => t.text_en), Array(4).fill("SIGN"));
  assert.equal(out.image_texts[0].text_zh, "牌");
});

test("text the poller already read is not read again", async () => {
  const out = await translate({ image_texts: [{ url: "https://cdn/1.jpg", text_en: "READ" }], image_urls: ["https://cdn/1.jpg"] });
  assert.deepEqual(fetched, []);
  assert.equal(out.image_texts[0].text_en, "READ");
});

test("an image that cannot be fetched becomes a warning; NONE means no text", async () => {
  assert.equal((await translate({ image_urls: ["https://cdn/1.jpg"] }, ai({ vision: () => "NONE." }))).image_texts[0].text_en, "");
  globalThis.fetch = async () => new Response("gone", { status: 403 });
  const out = await translate({ caption: "hi", image_urls: ["https://cdn/1.jpg"] });
  assert.match(out.warnings.join(), /image 1: Worker OCR skipped \(fetch failed: HTTP 403\)/);
  assert.equal(out.caption_zh, "譯文");
});

test("the main hashtag is added when missing and non-hashtags are dropped", async () => {
  const caption = () => '{"caption_zh":"譯","seo_hashtags":["#科技","no-hash",7]}';
  assert.deepEqual((await translate({ source: "hawley" }, ai({ caption }))).seo_hashtags, ["#霍利", "#科技"]);
});

test("each source gets its own name rule in the prompt", async () => {
  const calls = [];
  await translate({ source: "trump", caption: "hi" }, ai({ calls }));
  assert.match(calls[0].prompt, /特朗普總統/);
  assert.doesNotMatch(calls[0].prompt, /霍利參議員/);
});

test("the en target makes one SEO call and translates nothing", async () => {
  const calls = [];
  const out = await translate(
    { target: "en", source: "trump", caption: "hi", segments: [{ i: 0, text_en: "Hello" }] },
    ai({ calls, caption: () => '{"seo_hook":"Big news","seo_hashtags":["#AI"]}' }),
  );
  assert.equal(calls.length, 1);
  assert.equal(out.caption_zh, "");
  assert.deepEqual(out.segments_zh, []);
  assert.deepEqual(out.seo_hashtags, ["#DonaldTrump", "#AI"]);
});

// Known bug, left for a product fix: when PaddleOCR throws on an image, poll.py sends a LOCAL path as image_texts[].url with
// empty text. The slot takes that path over image_urls[i], so the fallback is skipped without a warning.
test("the poller's failed OCR falls back to image_urls", { todo: "local path in image_texts hides image_urls" }, async () => {
  const out = await translate({ image_texts: [{ url: "images/S1/img0.jpg", text_en: "" }], image_urls: ["https://cdn/1.jpg"] });
  assert.equal(out.image_texts[0].text_en, "SIGN");
});

// Known bug, left for a product fix: lockScriptSync(…, "zh-Hant") also swaps Hong Kong words for Taiwan ones, so the name the
// prompt demands (特朗普) leaves the Worker as 川普, in the main hashtag too.
test("Hong Kong wording survives the script lock", { todo: "the zh-Hant lock rewrites HK words as Taiwan words" }, async () => {
  const out = await translate(
    { source: "trump", caption: "hi" },
    ai({ caption: () => '{"caption_zh":"特朗普總統談人工智能","seo_hashtags":["#科技"]}' }),
  );
  assert.equal(out.caption_zh, "特朗普總統談人工智能");
  assert.deepEqual(out.seo_hashtags, ["#特朗普", "#科技"]);
});
