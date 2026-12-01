#!/bin/bash
# 把 Homebrew 的 ffmpeg / ffprobe 連同它們需要的函式庫複製出來，改成用相對路徑找函式庫，
# 這樣包進 App 之後，使用者的電腦不需要安裝 Homebrew 也能用。
set -euo pipefail
OUT="${1:-build/ffmpeg}"
rm -rf "$OUT" && mkdir -p "$OUT/bin" "$OUT/libs"
for tool in ffmpeg ffprobe; do
  src="$(readlink -f "$(command -v $tool)")"
  cp "$src" "$OUT/bin/$tool"
  chmod u+w "$OUT/bin/$tool"
done
dylibbundler -of -cd -b -ns \
  -x "$OUT/bin/ffmpeg" -x "$OUT/bin/ffprobe" \
  -d "$OUT/libs" -p "@executable_path/../libs/" >/dev/null 2>&1
# 改過路徑的檔案要重新做 ad-hoc 簽章，Apple Silicon 才能執行
codesign --force -s - "$OUT"/libs/*.dylib "$OUT"/bin/* 2>/dev/null
echo "ffmpeg 打包完成：$(du -sh "$OUT" | cut -f1)，函式庫 $(ls "$OUT/libs" | wc -l | tr -d ' ') 個"
