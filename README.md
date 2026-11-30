# concert-cut

自動剪輯演唱會影片的命令列工具：把一支自己拍的長錄影，自動分成歌曲與談話，輸出整首歌、精華片段與雙語字幕。

> 🚧 開發中（目前目標：v0.1）。完整規格見 [SPEC.md](SPEC.md)。

## 需求

- macOS（Apple Silicon）
- [ffmpeg](https://ffmpeg.org/)：`brew install ffmpeg`
- [uv](https://docs.astral.sh/uv/)：`brew install uv`

## 使用方式（規劃中）

```bash
concert-cut analyze 演唱會.mp4 --setlist setlist.txt
concert-cut review
concert-cut render --burn
```

## 連網功能

辨識歌名（Shazam，非官方 API）、抓歌詞（LRCLIB）與翻譯會連網，可用 `--no-online` 全部關閉。

## 免責聲明

許多演唱會禁止拍攝。公開發布前，請自行確認主辦方規定與著作權。本工具只處理使用者自己提供的本機檔案。

## 授權

[AGPL-3.0](LICENSE)。貢獻程式碼前需簽署 CLA。
