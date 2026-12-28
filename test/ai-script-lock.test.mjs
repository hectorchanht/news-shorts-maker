import { readFileSync } from "node:fs";
// Every translated field is Traditional Chinese, whatever the model wrote (conv-690).
import assert from "node:assert/strict";
import { test } from "node:test";
import { findScriptLeaks } from "@dawn-studio/zh-convert";
import worker from "../src/index.js";

const AI = {
  run: async (_model, { prompt }) => ({
    response: JSON.stringify(
      prompt.includes("segments_zh")
        ? { segments_zh: [{ i: 0, text_zh: "参议员说话了" }] }
        : { caption_zh: "参议院听证会\n科技公司", image_texts_zh: ["儿童安全"], seo_hook: "🔥 霍利开战", seo_hashtags: ["#霍利", "#听证会", "#JoshHawley"] },
    ),
  }),
};
const translate = async (body) =>
  (await worker.fetch(new Request("https://x/translate", { method: "POST", body: JSON.stringify(body) }), { AI })).json();
const input = { caption: "Hearing", image_texts: [{ url: "", text_en: "Child safety" }], segments: [{ i: 0, text_en: "The senator spoke" }] };

test("a Simplified translation leaves as Traditional", async () => {
  const out = await translate(input);
  assert.deepEqual(out.warnings, []);
  assert.equal(out.caption_zh, "參議院聽證會\n科技公司");
  assert.equal(out.image_texts[0].text_zh, "兒童安全");
  assert.equal(out.segments_zh[0].text_zh, "參議員說話了");
  assert.deepEqual(out.seo_hashtags, ["#霍利", "#聽證會", "#JoshHawley"]);
  assert.deepEqual(await findScriptLeaks(JSON.stringify(out), "zh-Hant"), []);
});

// A push to main deploys `hawley-translator` only. `hawley-translator-hk` is an old copy put up by hand: on 2026-12-28 it
// still returned Simplified after this lock was live.
test("the poller calls the Worker that git deploys", () => {
  const urls = readFileSync(new URL("../scripts/poll.py", import.meta.url), "utf8").match(/https:\/\/[\w-]+\.gowithin\.workers\.dev/g);
  assert.deepEqual([...new Set(urls)], ["https://hawley-translator.gowithin.workers.dev"]);
});
