"""把字幕燒進影片。

Homebrew 的 ffmpeg 通常沒有 libass／drawtext，所以這裡用 Pillow 把每句字幕畫成透明 PNG
（整個畫面大小），再用 ffmpeg 的 concat + overlay 依時間疊上去，不需要特別編譯的 ffmpeg。
"""

from __future__ import annotations

import glob
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .subtitles import SubLine

# 各種文字優先用的字型（macOS 內建；其他系統試 Noto CJK）
_FONT_CANDIDATES = {
    "hangul": ["/System/Library/Fonts/AppleSDGothicNeo.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"],
    "kana": [
        "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    ],
    "han": [
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    ],
    "latin": ["/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/Helvetica.ttc"],
}


def _script(text: str) -> str:
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3:
            return "hangul"
        if 0x3040 <= o <= 0x30FF:
            return "kana"
    if any(0x4E00 <= ord(ch) <= 0x9FFF for ch in text):
        return "han"
    return "latin"


@lru_cache(maxsize=64)
def _font(script: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    override = os.environ.get("CONCERT_CUT_FONT")
    paths = ([override] if override else []) + _FONT_CANDIDATES.get(script, []) + _FONT_CANDIDATES["han"]
    for pattern in paths:
        for path in sorted(glob.glob(pattern)) or ([pattern] if os.path.exists(pattern) else []):
            try:
                # .ttc 的第 0 個通常是一般字重；Apple SD Gothic Neo 用粗一點的比較清楚
                index = 6 if path.endswith("AppleSDGothicNeo.ttc") else 0
                return ImageFont.truetype(path, size, index=index)
            except Exception:
                try:
                    return ImageFont.truetype(path, size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _wrap(text: str, font, max_width: int, draw: ImageDraw.ImageDraw) -> list[str]:
    """太長的句子自動換行（有空白就在空白處斷，中日文逐字斷）。"""
    if draw.textlength(text, font=font) <= max_width:
        return [text]
    tokens = text.split(" ") if " " in text else list(text)
    sep = " " if " " in text else ""
    lines, cur = [], ""
    for tok in tokens:
        trial = f"{cur}{sep}{tok}" if cur else tok
        if draw.textlength(trial, font=font) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = tok
    if cur:
        lines.append(cur)
    return lines


def render_frame(line: SubLine, width: int, height: int) -> Image.Image:
    """一句字幕 → 和影片一樣大的透明圖（字在下方）。原文在上、中文翻譯在下。"""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    base = max(18, int(min(width, height) * 0.045))
    rows: list[tuple[str, ImageFont.FreeTypeFont]] = []
    for text, scale in ((line.text, 1.0), (line.translation, 0.9)):
        if not text:
            continue
        font = _font(_script(text), int(base * scale))
        rows += [(t, font) for t in _wrap(text, font, int(width * 0.9), draw)]
    gap = int(base * 0.25)
    heights = [draw.textbbox((0, 0), t, font=f)[3] for t, f in rows]
    total = sum(heights) + gap * (len(rows) - 1)
    y = height - int(height * 0.08) - total
    stroke = max(2, base // 12)
    for (text, font), h in zip(rows, heights):
        w = draw.textlength(text, font=font)
        draw.text(
            ((width - w) / 2, y), text, font=font, fill=(255, 255, 255, 255),
            stroke_width=stroke, stroke_fill=(0, 0, 0, 220),
        )
        y += h + gap
    return img


def build_overlay(
    lines: list[SubLine], clip_start: float, clip_end: float, width: int, height: int, workdir: Path
) -> Path | None:
    """產生 ffmpeg concat 清單：字幕圖片依時間排好，空檔放透明圖。回傳清單檔路徑。"""
    inside = sorted(
        (l for l in lines if l.end > clip_start and l.start < clip_end), key=lambda l: l.start
    )
    if not inside:
        return None
    workdir.mkdir(parents=True, exist_ok=True)
    blank = workdir / "blank.png"
    Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(blank)
    entries: list[tuple[Path, float]] = []
    t = clip_start
    for n, line in enumerate(inside):
        s, e = max(line.start, t), min(line.end, clip_end)
        if e <= s:
            continue
        if s > t:
            entries.append((blank, s - t))
        png = workdir / f"line_{n:03d}.png"
        render_frame(line, width, height).save(png, optimize=True)
        entries.append((png, e - s))
        t = e
    if clip_end > t:
        entries.append((blank, clip_end - t))
    listing = workdir / "overlay.txt"
    text = "ffconcat version 1.0\n"
    for path, dur in entries:
        text += f"file '{path.as_posix()}'\nduration {dur:.3f}\n"
    text += f"file '{entries[-1][0].as_posix()}'\n"  # concat 規定最後一張要重複一次
    listing.write_text(text, encoding="utf-8")
    return listing
