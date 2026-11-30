"""分析與輸出的共用流程：命令列與網頁介面都呼叫這裡。"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from . import media
from .segment import SegmentParams, segment
from .timeline import Timeline

Log = Callable[[str], None]
Progress = Callable[[int, int, str], None]


def _noop_log(_: str) -> None:
    pass


def _noop_progress(_d: int, _t: int, _l: str = "") -> None:
    pass


def project_dir(video: Path, output_root: Path) -> Path:
    return output_root / video.stem


def _cache_key(video: Path) -> dict:
    st = video.stat()
    return {"source": str(video), "size": st.st_size, "mtime": st.st_mtime}


def analyze(
    video: Path,
    output_root: Path,
    params: SegmentParams | None = None,
    reclassify: bool = False,
    log: Log = _noop_log,
    progress: Progress = _noop_progress,
) -> Path:
    """分析影片並寫出 timeline.json，回傳它的路徑。"""
    video = video.expanduser().resolve()
    if not video.exists():
        raise media.MediaError(f"找不到影片：{video}")
    out_dir = project_dir(video, output_root.expanduser().resolve())
    out_dir.mkdir(parents=True, exist_ok=True)
    info = media.probe(video)

    from .classify import FrameScores, classify  # 延後載入：torch 很大

    frames_path = out_dir / "frames.npz"
    meta_path = out_dir / "frames_meta.json"
    key = _cache_key(video)
    cached = (
        not reclassify
        and frames_path.exists()
        and meta_path.exists()
        and json.loads(meta_path.read_text()) == key
    )
    if cached:
        log("使用已存的音訊分析結果")
        scores = FrameScores.load(frames_path)
    else:
        t0 = time.time()
        log("抽取音訊……")
        audio = media.load_audio(video)
        log("分析音訊（第一次執行會先下載模型，約 350MB）……")
        scores = classify(audio, progress=lambda d, t: progress(d, t, "秒"))
        scores.save(frames_path)
        meta_path.write_text(json.dumps(key))
        log(f"音訊分析花了 {time.time() - t0:.0f} 秒")

    tl = Timeline(source=str(video), duration=info.duration, segments=segment(scores, info.duration, params))
    tl.assign_labels()

    tl_path = out_dir / "timeline.json"
    if tl_path.exists():
        shutil.copy(tl_path, tl_path.with_suffix(".json.bak"))
        log("舊的 timeline.json 已備份成 timeline.json.bak")
    tl.save(tl_path)
    return tl_path


def render(
    timeline_path: Path,
    indices: list[int] | None = None,
    pad: float = 2.0,
    copy: bool = False,
    progress: Progress = _noop_progress,
) -> list[Path]:
    """輸出指定段落（timeline.segments 的索引）；indices=None 時輸出全部歌曲。"""
    from .render import render_segments

    tl = Timeline.load(timeline_path)
    if indices is None:
        indices = [i for i, s in enumerate(tl.segments) if s.kind == "song"]
    return render_segments(tl, timeline_path.parent, indices, pad=pad, copy=copy, progress=progress)
