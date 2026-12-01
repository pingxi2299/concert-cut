# concert-cut

自動剪輯演唱會影片的命令列工具：把一支自己拍的長錄影，自動分成歌曲與談話，輸出整首歌、精華片段與雙語字幕。

> 🚧 開發中：v0.3 已可用（自動分段、辨識歌名、歌詞字幕、輸出整首歌）。完整規格見 [SPEC.md](SPEC.md)。

## 下載 Mac App（最簡單）

到 [Releases](https://github.com/pingxi2299/concert-cut/releases) 下載 `Concert-Cut-<版本>-arm64.dmg`（Apple Silicon），打開後把 **Concert Cut** 拖到「應用程式」。

> ⚠️ App 目前沒有 Apple 簽章。第一次打開會被擋下：到「系統設定 → 隱私權與安全性」，在下方找到 Concert Cut，按「**仍要打開**」。之後就能正常開啟。

- 打開就能用，不用先設定。分析結果由 App 自己保管（`~/Library/Application Support/Concert Cut/projects/`）
- 每場演唱會**第一次輸出時**才選影片要放哪個資料夾，之後會記住；要換的話按輸出按鈕旁的「更改…」
- App 內建 ffmpeg，不需要另外安裝
- 第一次分析、辨識歌名時會下載 AI 模型（音訊分類約 350MB、Whisper 約 1.6GB），之後就不用再下載
- 翻譯要用 Claude Code 的話，需要先安裝並登入 Claude Code；或設定 DeepL 金鑰
- 執行紀錄在 `~/Library/Logs/Concert Cut/concert-cut.log`

### 自己打包 App

```bash
brew install ffmpeg dylibbundler
uv sync
./packaging/build_app.sh
```

會產生 `dist/Concert Cut.app` 和 `dist/Concert-Cut-<版本>-arm64.dmg`。內建的 ffmpeg 來自 Homebrew（GPL 授權），以原始執行檔加上函式庫的方式包進 App。

## 需求（從原始碼執行）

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
4. 按「📝 歌詞字幕」：抓歌詞、對齊現場版、翻成中文；播放時影片上會直接預覽字幕
5. 勾選要輸出的段落，按「輸出」（檔名會用歌名；有字幕會一起輸出 .srt，勾「燒進字幕」會畫進影片）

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

# 4.（可選）產生歌詞字幕：對齊現場版、翻成中文
uv run concert-cut subtitles output/演唱會

# 5. 輸出每首完整歌曲到 output/演唱會/songs/（有字幕會一起輸出 .srt；--burn 燒進影片）
uv run concert-cut render output/演唱會 --burn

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

### 歌詞字幕

1. **歌詞來源**：專案資料夾 `lyrics/` 裡你放的檔案（`song_01.lrc`、`.txt` 或用歌名當檔名）→ LRCLIB（優先有時間戳記的版本）→ 都沒有時可選擇直接用 Whisper 聽寫（`--whisper-fallback`，準確度差）
2. **對齊現場版**：Whisper 聽出整首歌每個字的時間，每句歌詞找最像的位置當錨點，再算出「現場時間 = a × 錄音室時間 + b」，沒對到的句子用公式推算（現場前奏長短、速度快慢都會考慮）
3. **翻譯**（台灣繁體中文，中文歌不翻）：
   - **Claude Code**（預設）：呼叫已登入的 `claude -p`，用你的 Claude 訂閱方案額度（官方支援的 headless 用法；訂閱方案從每月的 Agent SDK 額度扣）
   - **DeepL**：設定環境變數 `DEEPL_API_KEY`（免費方案每月 50 萬字）
   - 都沒有就只有原文
4. **輸出**：雙語 `.srt`（原文在上、中文在下）跟影片放在一起；`--burn` 會把字幕畫進影片。因為 Homebrew 的 ffmpeg 沒有字幕濾鏡，燒字幕是用 Pillow 畫成圖片再疊上去，不需要特別編譯 ffmpeg。可以用環境變數 `CONCERT_CUT_FONT` 指定字型。

### 目前限制

- 兩首歌之間沒有停頓（直接接下一首）時，會被當成同一首。
- 偵測邊界大約有 1–2 秒誤差。
- Shazam 是非官方 API，可能隨時失效或被暫時擋掉；失效時仍可只用歌單。

### 規劃中

```bash
# v0.4 廣角／特寫與穩定、v0.5 MC 字幕、v0.6 精華候選（網頁介面）
```

## 連網功能

辨識歌名（Shazam，非官方 API）、抓歌詞（LRCLIB）與翻譯會連網，可用 `--no-online` 全部關閉。

## 免責聲明

許多演唱會禁止拍攝。公開發布前，請自行確認主辦方規定與著作權。本工具只處理使用者自己提供的本機檔案。

## 授權

[AGPL-3.0](LICENSE)。貢獻程式碼前需簽署 CLA。
