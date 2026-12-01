"""依時間軸輸出影片。整首歌一刀都不剪，只在前後多留一點緩衝。"""

from __future__ import annotations

import re
from pathlib import Path

from . import media
from .timeline import Segment, Timeline

_UNSAFE = re.compile(r'[\\/:*?"<>|\n\r\t]+')
_FOLDER = {"song": "songs", "mc": "mc", "other": "other"}


def safe_name(text: str) -> str:
    return _UNSAFE.sub("_", text).strip(" ._") or "untitled"


def segment_filename(number: int, seg: Segment) -> str:
    name = seg.title or seg.label or f"{seg.kind}_{number:02d}"
    return f"{number:02d}_{safe_name(name)}.mp4"


def song_filename(index: int, seg: Segment) -> str:
    return segment_filename(index, seg)


def output_path(out_dir: Path, timeline: Timeline, index: int) -> Path:
    """段落的輸出位置：編號是它在同類段落中的順序（第幾首歌、第幾段 MC）。"""
    seg = timeline.segments[index]
    number = sum(1 for s in timeline.segments[: index + 1] if s.kind == seg.kind)
    return out_dir / _FOLDER[seg.kind] / segment_filename(number, seg)


def render_segments(
    timeline: Timeline,
    out_dir: Path,
    indices: list[int],
    pad: float = 2.0,
    copy: bool = False,
    progress=None,
    burn: bool = False,
    export_dir: Path | None = None,
) -> list[Path]:
    """輸出指定段落；有歌詞字幕時，旁邊一起放 .srt，burn=True 時把字幕燒進畫面。

    out_dir 是專案資料夾（讀字幕用），影片放到 export_dir（沒給就放專案資料夾）。
    """
    import tempfile

    from .subtitles import SubtitleStore, to_srt

    src = Path(timeline.source)
    info = media.probe(src)
    sub_lines = SubtitleStore(out_dir).lines()
    outputs: list[Path] = []
    for n, i in enumerate(indices, start=1):
        seg = timeline.segments[i]
        dst = output_path(export_dir or out_dir, timeline, i)
        if progress:
            progress(n - 1, len(indices), dst.name)
        start = max(0.0, seg.start - pad)
        end = min(info.duration, seg.end + pad)
        srt = to_srt(sub_lines, start, end) if sub_lines else ""
        srt_path = dst.with_suffix(".srt")
        if srt:
            srt_path.parent.mkdir(parents=True, exist_ok=True)
            srt_path.write_text(srt, encoding="utf-8")
        elif srt_path.exists():
            srt_path.unlink()  # 之前輸出過、現在沒有字幕了
        if burn and srt:
            from .burn import build_overlay

            with tempfile.TemporaryDirectory() as tmp:
                w, h = info.display_size
                listing = build_overlay(sub_lines, start, end, w, h, Path(tmp))
                media.cut(src, dst, start, end, info, copy=False, overlay=listing)
        else:
            media.cut(src, dst, start, end, info, copy=copy)
        outputs.append(dst)
    if progress:
        progress(len(indices), len(indices), "完成")
    return outputs


def render_songs(timeline: Timeline, out_dir: Path, pad: float = 2.0, copy: bool = False, progress=None) -> list[Path]:
    indices = [i for i, s in enumerate(timeline.segments) if s.kind == "song"]
    return render_segments(timeline, out_dir, indices, pad=pad, copy=copy, progress=progress)
