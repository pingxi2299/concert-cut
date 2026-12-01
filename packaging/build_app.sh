#!/bin/bash
# 一鍵打包：ffmpeg → App 圖示 → Concert Cut.app → Concert Cut.dmg
# 用法：./packaging/build_app.sh（在專案根目錄執行）
set -euo pipefail
cd "$(dirname "$0")/.."
# App 開著時重新打包，會把它正在用的檔案換掉，讓它卡住或當掉
if pgrep -f "dist/Concert Cut.app/Contents/MacOS/Concert Cut" >/dev/null; then
  echo "✋ dist/Concert Cut.app 正在執行，請先關掉再打包" >&2
  exit 1
fi
VERSION=$(uv run --no-sync python -c "import concert_cut; print(concert_cut.__version__)")

echo "▶ 1/4 打包 ffmpeg"
./packaging/bundle_ffmpeg.sh build/ffmpeg

echo "▶ 2/4 App 圖示"
[ -f packaging/ConcertCut.icns ] || uv run --no-sync python packaging/make_icon.py packaging/ConcertCut.icns

echo "▶ 3/4 PyInstaller（約 5–10 分鐘）"
uv run --no-sync pyinstaller packaging/ConcertCut.spec --noconfirm --log-level WARN \
  --distpath dist --workpath build/pyinstaller

echo "▶ 4/4 製作 .dmg"
STAGE=build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R "dist/Concert Cut.app" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="dist/Concert-Cut-${VERSION}-arm64.dmg"
rm -f "$DMG"
hdiutil create -volname "Concert Cut" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
echo "✅ 完成：$(du -sh "dist/Concert Cut.app" | cut -f1) 的 App、$(du -sh "$DMG" | cut -f1) 的 $DMG"
