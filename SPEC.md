# concert-cut 規格書

自動剪輯演唱會影片的命令列工具。輸入一支自己拍的長錄影，自動分出歌曲與談話，輸出整首歌、精華片段與雙語字幕。

## 基本資訊

| 項目 | 決定 |
|---|---|
| 形式 | 命令列工具（CLI），先給自己用，開源發布 |
| 授權 | AGPL-3.0，從第一天起要求貢獻者簽 CLA（CLA Assistant） |
| 技術 | Python 3.12、uv、ffmpeg |
| 目標硬體 | Apple M2、8GB RAM，全部本機執行 |
| 效能目標 | 1 小時影片在 2 小時內處理完 |
| 連網功能 | Shazam 辨識歌名、LRCLIB 歌詞、翻譯；皆可用 `--no-online` 關閉 |

## 輸入

- 自己拍的單支長錄影（大多直式，少數橫式），最長約 1 小時
- 類型：K-pop、J-pop 演唱會，含樂團演出
- 只處理本機檔案，不內建下載器
- 可選：歌單 `setlist.txt`、歌詞檔

## 處理流程

```
原始影片
 └─ 轉 480p proxy（只用於分析，最後輸出回到原始畫質）
     ├─ 音訊分段 → 歌曲 / MC / 其他
     ├─ 歌曲 → 歌名：Shazam → 使用者歌單 → song_01（找不到時通知使用者提供歌單）
     ├─ 歌曲 → 精華候選：歡呼聲前的段落、大合唱、副歌、成員 solo
     ├─ 每段 → 判斷廣角 / 特寫（自動偵測，可手動覆寫）
     │    ├─ 廣角 → 穩定畫面、聚焦舞台
     │    └─ 特寫 → 以人物為中心 reframe；沒拍到人、失焦的片段標低分
     ├─ MC → 說話者分離 + 語言判斷 → 剪掉翻譯老師 → 聽寫 → 翻譯
     └─ 歌曲 → 歌詞：LRCLIB → 使用者歌詞檔 →（Whisper 聽寫，預設關閉）→ 對齊 → 翻譯
                （找不到歌詞時通知使用者提供歌詞檔）
 └─ timeline.json（唯一資料來源）
 └─ 輸出 mp4 + .srt（+ --burn 燒成硬字幕）+ Shotcut 專案檔 .mlt
```

## 規則

- **分類**：歌曲、MC 談話、其他三類（短於 60 秒的音樂段落不算歌曲）
- **整首歌：一刀都不剪**，聲音連續，只做穩定與 reframe
- **MC：可以剪**，只剪翻譯老師
  - 用說話者分離把聲音分群，大部分時間講中文的那一群 = 翻譯老師
  - 整段 MC 都是中文（台灣歌手、樂團）時不剪
  - 剪掉的內容在本機網頁列出，可一鍵還原
  - 翻譯老師的話存成 `interpreter_ref.txt` 參考檔，不當字幕
- **精華**：每首歌挑出候選，在本機網頁預覽、勾選後輸出；另外串成 highlight reel
- **字幕**：雙語，原文在上、中文在下；中文歌只上單語字幕；預設只輸出 `.srt`，`--burn` 才燒成硬字幕
- **比例**：維持原始比例（直式裁切留到之後）
- **人物**：第一版不追蹤特定成員，只以畫面中的人為中心 reframe

## 翻譯後端（可切換）

| 後端 | 說明 | 順序 |
|---|---|---|
| `claude-code` | 呼叫 `claude -p`，使用 Claude 會員額度 | 預設 |
| `deepl` | DeepL API 免費額度 | 沒登入 Claude 時 |
| `local` | 本機小模型（MLX + Qwen 等級） | `--no-online` 時 |

之後可加：`anthropic-api`、`openai-api`、`codex`。

## 命令列（草稿）

```bash
concert-cut analyze 演唱會.mp4 --setlist setlist.txt   # 分析 → timeline.json + review.html
concert-cut review                                      # 開網頁：挑精華、確認剪掉的翻譯、修正分類
concert-cut render --burn                               # 輸出 mp4、srt、mlt
```

## 輸出結構

```
output/<影片名>/
 ├─ timeline.json
 ├─ songs/01_<歌名>.mp4 (+ .srt)
 ├─ highlights/01_<歌名>_hl1.mp4, highlight_reel.mp4
 ├─ mc/mc_01.mp4 (+ .srt, interpreter_ref.txt)
 ├─ review.html
 └─ project.mlt
```

## 版本順序

| 版本 | 內容 |
|---|---|
| v0.1 ✅ | 音訊分段 + 輸出整首歌（song_01）+ 與標準答案比對 + 本機網頁編輯介面 |
| v0.2 ✅ | 辨識歌名（Shazam 多數決 → 歌單錨點對應 → 流水號） |
| v0.3 ✅ | 歌詞字幕（LRCLIB 同步歌詞 → Whisper 錨點對齊 → Claude Code／DeepL 翻譯 → .srt／燒進影片） |
| v0.4 | 廣角 / 特寫判斷、穩定、reframe |
| v0.5 | MC 字幕（說話者分離、剪翻譯老師、雙語） |
| v0.6 | 精華候選（在網頁介面預覽、勾選後輸出） |
| 之後 | Shotcut 匯出、直式裁切、追蹤特定成員、多機位剪輯 |

## 評估方式

挑 1–2 支自己的影片，手動標出每首歌的開始與結束時間，存成 `eval/ground_truth/*.json`。每次修改都自動比對：邊界誤差幾秒、有沒有漏歌或多出來的歌。

## 剪輯軟體

- 工具直接輸出剪好的 mp4，用 VLLO 做最後修飾
- 開源剪輯軟體以 **Shotcut** 為主（輸出 `.mlt`）；Kdenlive 也讀 `.mlt`

## 實作前要查證

- 在程式裡呼叫 `claude -p` 使用會員額度是否符合使用條款
- VLLO 能否匯入 `.srt`
- `shazamio` 與 LRCLIB 是否仍可正常使用

## 商用前要換掉的元件

收費前，以下元件需要換成可商用的方案：

| 元件 | 商用替代 |
|---|---|
| Shazam 非官方 API | ACRCloud 等付費服務 |
| `claude -p` 會員額度 | Anthropic API（按用量計費） |
| DeepL 免費版 | DeepL 付費方案 |
| pyannote 模型 | 確認模型授權 |
| LRCLIB 歌詞 | 歌詞有版權，需另外處理 |

## 免責聲明（README 需註明）

許多演唱會禁止拍攝，公開發布前請自行確認主辦方規定與著作權。本工具只處理使用者自己提供的本機檔案。
