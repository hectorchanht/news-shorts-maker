# news-shorts-maker

**[繁體中文](README.md) | [English](README.en.md)**

多來源 Instagram 自動翻譯 pipeline，為下列翻譯 fan account 產生繁體中文（香港用語）
譯文：

- [@snhawleytranslatorhkunofficial](https://www.instagram.com/snhawleytranslatorhkunofficial)：翻譯美國參議員 Josh Hawley 的 post（[@senatorhawley](https://www.instagram.com/senatorhawley)）。
- [@trumptranslatorhkunofficial](https://www.instagram.com/trumptranslatorhkunofficial)：翻譯 Donald Trump 的 post（[@realdonaldtrump](https://www.instagram.com/realdonaldtrump)）。

範圍：**post caption + 圖片中可見的文字**。（暫）不包括影片 transcription。

> ⛔ **人手審核關卡為強制。** 本 pipeline 只草擬譯文。
> 絕不自動發佈任何內容至 Instagram：每份草稿均須由真人審閱並
> 批准，方可發佈。見下文「尚待完成」。

## 架構（文字說明）

```
┌──────────────────┐      ┌─────────────────────────┐      ┌──────────────────────┐
│  cron on Linux   │      │  Cloudflare Worker      │      │  human reviewer      │
│  VM (this repo:  │      │  `news-shorts-maker`    │      │  (Hector)            │
│  scripts/poll.py)│      │  src/index.js           │      │                      │
│                  │      │                         │      │  reads               │
│  1. instagram-cli│ POST │  4. translate caption   │ JSON │  review_queue.json   │
│     reads latest │─────▶│     + OCR text via      │─────▶│  + downloaded media  │
│     source posts │/trans│     Workers AI LLM into │      │                      │
│     (`--source  │ late │     Traditional Chinese │      │  approves → publish  │
│     hawley|trump│      │     (HK 書面語；per-    │      │  manually (IG app    │
│     newer than  │      │     source name rules)  │      │  or future poster)  │
│  2. resolve image│      │  No DB, no secrets,     │      │                      │
│     via oEmbed   │      │  no posting. OCR only   │      │                      │
│  3. OCR: Paddle- │      │  as fallback when the   │      │                      │
│     OCR on VM    │      │  VM can't run PaddleOCR │      │                      │
│                  │      │                         │      │                      │
│  5. append draft │      │                         │      │                      │
│     to review    │      │                         │      │                      │
│     queue, save  │      │                         │      │                      │
│     watermark    │      │                         │      │                      │
└──────────────────┘      └─────────────────────────┘      └──────────────────────┘
```

每個新 post 的資料流程：

1. **Poll**：`scripts/poll.py` 向 `instagram-cli` 查詢 `@senatorhawley` 的最新 post，
   並濾除 `watermark.json` 內已有的 id。
2. **解析媒體**：圖片 URL 來自 Instagram 公開的 oEmbed endpoint
   （`/api/v1/oembed/` → `thumbnail_url`，即 scontent CDN URL），適用於
   所有 post 類型。純圖片 post 正因此得以處理，因為
   `instagram-cli` 完全不提供其媒體 URL。（Carousel：只取第一張圖。）
   Reel 則 fallback 至 `yt-dlp --print thumbnail`。
3. **OCR（兩層）**：Tier 1 為 PaddleOCR **PP-OCRv5**（`PP-OCRv5_mobile_det` +
   `en_PP-OCRv5_mobile_rec`，score threshold 0.5），引擎及設定與
   realufo.org 的 crawler *完全相同*（`realufo/crawler/ingest/ocr.py`）。
   PaddleOCR 需要 Python + native lib，無法在 Cloudflare
   Worker 內執行；故在此 VM 上經 `.venv-ocr` venv 執行（見「Cron 設定」）。
   Tier 2（fallback）：若 PaddleOCR 無法在 VM 執行，poller 會一併送出
   圖片 URL，由 Worker 以 Workers AI vision model 作 OCR；
   因此無論如何均可抽取圖片文字。草稿會記錄文字由哪一層
   產生（經 `warnings`）。
4. **翻譯**：caption + OCR 所得文字連同來源名稱，POST 至 Worker 的
   `/translate`；Worker 回傳繁體中文
   （HK 書面語，按來源套用譯名規則：Hawley 譯霍利，Trump 譯特朗普；
   保留 @mentions/#hashtags 及換行）。
5. **排隊**：下載媒體並加上 watermark（圖片：PIL 底部橫條；
   影片：以 yt-dlp 取完整 mp4 + ffmpeg drawtext 燒錄；原檔保留為
   `src*`，發佈者為已加 watermark 的 `img*`/`clip*`），草稿
   （EN + ZH + OCR 結果 + warnings）附加至 `review_queue.json`，
   watermark 隨之推進。

## Deploy Worker

Cloudflare API token 在 operator VM 上**無法**使用（所有 token 在該處均回 401），
故 deploy 一律經 dashboard，絕不在此執行 `wrangler deploy`。

1. Cloudflare dashboard → **Workers & Pages** → **Create** → **Connect to Git**。
2. 選擇 `hectorchanht/news-shorts-maker` repo，branch `main`。
3. Build 設定：無須 build command（純 JS worker）。git
   integration 會在每次 push 至 `main` 時自動 deploy。
4. 在 **Bindings** 下，確認 **AI** binding 存在（Workers AI）。
   `wrangler.toml` 已宣告 `[ai] binding = "AI"`，無須 secret。
5. 記下 `*.workers.dev` URL → 在 VM 上設為 `HAWLEY_TRANSLATOR_URL`。
6. Smoke test：`GET /health` 應回傳 `{"ok":true}`。

## Cron 設定（VM）

```bash
# 只需一次：PaddleOCR 專用 venv（體積大：連 paddlepaddle 約 2 GB）
python3 -m venv ~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr
~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr/bin/pip install -r scripts/requirements.txt

# 每 4 小時：poll、OCR、翻譯，將草稿排隊待審
0 */4 * * * HAWLEY_TRANSLATOR_URL=https://news-shorts-maker.<acct>.workers.dev \
  ~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr/bin/python \
  /path/to/news-shorts-maker/scripts/poll.py --source hawley \
  --state-dir ~/workspace/goals/hawley-ig-auto-translate-bot/hidden_files \
  >> ~/workspace/goals/hawley-ig-auto-translate-bot/hidden_files/poll.log 2>&1

# Trump 同理（每個來源各有獨立的 watermark + review queue 檔案）
30 */4 * * * HAWLEY_TRANSLATOR_URL=https://news-shorts-maker.<acct>.workers.dev \
  ~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr/bin/python \
  /path/to/news-shorts-maker/scripts/poll.py --source trump \
  --state-dir ~/workspace/goals/hawley-ig-auto-translate-bot/hidden_files \
  >> ~/workspace/goals/hawley-ig-auto-translate-bot/hidden_files/poll_trump.log 2>&1
```

先作 dry run（列出新 post，不翻譯任何內容）：

```bash
~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr/bin/python scripts/poll.py --dry-run            # hawley
~/workspace/goals/hawley-ig-auto-translate-bot/.venv-ocr/bin/python scripts/poll.py --source trump --dry-run  # trump
```

## 尚待完成（本 scaffold 未涵蓋）

- [x] **已建立 Trump 翻譯 IG 帳戶**，2026-10-05：`@trumptranslatorhkunofficial`（顯示名稱 美國特朗普總統香港翻譯(非官方)）。`SOURCES["trump"]` 內的 watermark 文字已相符，無須改動 code。
- [ ] **由 Hector 將 `@snhawleytranslatorhkunofficial` 連結至 Muse**，於 Meta
      Accounts Center 操作（現時只連結了 `@realufo_org`，故暫時無法
      向該翻譯帳戶發佈任何內容）。注意：Meta 每個 Accounts Center 只容許**一個**
      Meta 帳戶，而該名額已由不可移除的
      `@realufo_org` 連結佔用（poller 經它讀取來源）；
      新的 Trump 帳戶亦會遇到同一障礙。預計兩個帳戶均須
      經 IG app 人手發佈。
- [ ] **任何 live 自動發佈之前，須取得明確批准。** 發佈 = 以 Hector
      名義發送；按 Hector 的既定規則，此舉須獲其明確准許。
      在此之前，pipeline 刻意保留審核關卡。
- [ ] **審核隊列的批准流程**：決定在何處批准草稿
      （例如仿照 RealUFO Shorts 流程的 Telegram gate，或人手在 IG 發佈）。
- [ ] 日後可選：影片 transcription、carousel 多圖解析、
      自動發佈獲批後的定時 poster。

## 已知限制

- operator VM 無法以 `huggingface_hub` 下載 PaddleOCR 的 model
  （egress proxy 會破壞 HF URL）。請改用
  `curl -L` 下載至 `~/.paddlex/official_models/<model>/`，並另外執行
  `pip install paddlepaddle`（paddleocr 不會自動安裝它）。
  備註（2026-10-05）：PaddlePaddle 3.3.1 的 oneDNN executor 在此 VM 上執行
  `PP-OCRv5_mobile_det` 會失敗（`ConvertPirAttribute2RuntimeAttribute`
  unimplemented）；相同的 pinned version 在 GitHub Actions 則運作正常。
  runtime 修復之前，此 VM 由 Worker 的 vision-model OCR fallback
  補上。
- oEmbed `thumbnail_url` 為 640px，carousel 亦只提供第一張圖；
  細小文字及 carousel 其後各張不會作 OCR（caption 仍會翻譯）。
- `scontent` CDN URL 會過期；poller 會即時下載本機副本，
  供審核存檔之用。切勿儲存這些 URL。
- Workers AI free tier：每日 10,000 neurons；每日翻譯數個 post
  綽綽有餘。
