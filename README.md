# concert-cut

自動剪輯演唱會影片的命令列工具：把一支自己拍的長錄影，自動分成歌曲與談話，輸出整首歌、精華片段與雙語字幕。

> 🚧 開發中：v0.2 已可用（自動分段、辨識歌名、輸出整首歌）。完整規格見 [SPEC.md](SPEC.md)。

## 需求

- macOS（Apple Silicon）
- [ffmpeg](https://ffmpeg.org/)：`brew install ffmpeg`
- [uv](https://docs.astral.sh/uv/)：`brew install uv`

## 安裝

```bash
git clone <repo> && cd concert-cut
uv sync
```

## 使用方式

### 網頁介面（推薦）

```bash
uv run concert-cut ui
```

會自動用瀏覽器打開 `http://127.0.0.1:8765/`（只在本機，不會連到外部）：

1. 選影片、填**歌手／團體（必填）**，按「開始分析」（有進度條）；可以順便貼上歌單或可能會唱的歌
2. 在時間軸上檢查分段：點一下跳到那裡播放，拖曳邊界調整，改類型、填歌名
3. 按「🎵 辨識歌名」：先用 Shazam 聽，認不出來的再照順序從歌單填入
4. 勾選要輸出的段落，按「輸出」（檔名會用歌名）

| 快捷鍵 | 功能 |
|---|---|
| 空白鍵 | 播放／暫停 |
| ← → | 倒退／快轉 5 秒（加 Shift 為 1 秒） |
| ↑ ↓ | 上一段／下一段 |
| S | 在播放位置切開 |
| M | 和下一段合併 |
| [ ] | 把選取段落的開始／結束設成播放位置 |
| 1 2 3 | 改成 歌曲／MC／其他 |
| ⌘Z / ⌘S | 復原／儲存 |
| ⌘＋滾輪 | 縮放時間軸 |
| 滾輪／觸控板 | 左右捲動時間軸（播放中捲動會暫停跟隨，按「回到播放位置」恢復） |
| 拖曳播放頭 | 在時間軸上按住左右拖，直接跳到想看的位置 |

iPhone 拍的 HEVC 影片請用 Safari 或新版 Chrome 播放。

### 命令列

```bash
# 1. 分析：自動分成 歌曲 / MC / 其他、辨識歌名，產生 output/演唱會/timeline.json
#    歌手必填（用來比對歌詞）；不連網時改加 --no-online
uv run concert-cut analyze 演唱會.mp4 --artist DAY6

# 2.（可選）用 concert-cut ui 或直接改 timeline.json 修正時間或分類

# 3.（可選）重新辨識歌名，或補上歌單
uv run concert-cut identify output/演唱會 --setlist setlist.txt

# 4. 輸出每首完整歌曲到 output/演唱會/songs/
uv run concert-cut render output/演唱會

# 4.（可選）跟手動標註的標準答案比對準確度
uv run concert-cut eval output/演唱會 eval/ground_truth/演唱會.json

# 分析時就帶上歌單；或完全不連網
uv run concert-cut analyze 演唱會.mp4 --artist DAY6 --setlist setlist.txt
uv run concert-cut analyze 演唱會.mp4 --no-online
```

- 第一次執行 `analyze` 會下載音訊模型（約 350MB）。
- 音訊分析結果會快取；只調整分段參數（如 `--music-threshold`、`--min-song`）時不會重跑模型。
- `render` 預設用 M2 硬體編碼器輸出 HEVC，保留 10-bit / HDR；加 `--copy` 可以更快，但起點會對齊到關鍵影格。
- 每首歌前後預設多留 2 秒（`--pad`）。
- 標準答案格式見 [eval/ground_truth/example.json](eval/ground_truth/example.json)。

### 辨識歌名

順序是 **Shazam → 歌詞比對 → 歌單 → 保留 song_01**：

- **Shazam**：每首歌取中段 3 個 12 秒片段，多數決。只送出音訊指紋，不會上傳音訊。現場錄音（尖叫、回授、現場版編曲）常常認不出來。
- **歌詞比對**：歌手名稱中文、韓文、日文、英文都可以（例如 `告五人` 或 `Accusefive`、`아이유` 或 `IU`），會先在各地區的 iTunes 找出是哪位歌手，再取得他的歌曲清單，並用 YouTube Music（非官方 API，失敗就略過）補上 iTunes 沒有的歌；從 LRCLIB 抓歌詞（快取在 `~/.cache/concert-cut/lyrics/`），再用 Whisper 在本機聽出每首歌的兩段歌詞來比對。現場版編曲不同但歌詞一樣，所以通常比 Shazam 準。第一次會下載 Whisper 模型（約 1.6GB），每首歌約需 20–60 秒。
- **歌單／候選歌**：純文字，每行一首（可以有 `1.` 之類的編號，`#` 開頭是註解）。
  - 歌詞比對會**先在這些歌裡找**（比較準），找不到再找歌手的全部歌曲。沒填歌手時，會從這些歌名自動推測歌手。
  - **照演出順序**（預設）：認不出來的歌會依序填入。Shazam／歌詞認出且對得上歌單的歌會當「錨點」，錨點之間的歌數一致才填，所以偵測漏一首只會影響那一段。
  - **不照順序**（網頁取消勾選，或 `--setlist-unordered`）：只當候選，可以亂序、也可以多放可能會唱的歌；認不出來的就空著，不會亂填。
  - **翻唱**：寫成「歌名 - 原唱」（例如 `Butterfly - Loveholics`），會用原唱去找歌詞，認出來後顯示「原唱 Loveholics」。原唱建議用英文名寫，資料庫比較常用英文名。
- **你手動輸入的歌名永遠不會被覆蓋。**歌名旁邊會標示來源：Shazam／歌單／手動。

### 目前限制

- 兩首歌之間沒有停頓（直接接下一首）時，會被當成同一首。
- 偵測邊界大約有 1–2 秒誤差。
- Shazam 是非官方 API，可能隨時失效或被暫時擋掉；失效時仍可只用歌單。

### 規劃中

```bash
concert-cut render --burn                               # v0.3 歌詞字幕、v0.5 MC 字幕
# v0.4 廣角／特寫與穩定、v0.6 精華候選（網頁介面）
```

## 連網功能

辨識歌名（Shazam，非官方 API）、抓歌詞（LRCLIB）與翻譯會連網，可用 `--no-online` 全部關閉。

## 免責聲明

許多演唱會禁止拍攝。公開發布前，請自行確認主辦方規定與著作權。本工具只處理使用者自己提供的本機檔案。

## 授權

[AGPL-3.0](LICENSE)。貢獻程式碼前需簽署 CLA。
