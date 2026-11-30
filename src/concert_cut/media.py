"""ffmpeg / ffprobe 的薄包裝。"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class MediaError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise MediaError(f"找不到 {tool}，請先執行：brew install ffmpeg")


@dataclass
class VideoInfo:
    duration: float
    width: int
    height: int
    codec: str
    pix_fmt: str
    color_primaries: str | None
    color_transfer: str | None
    color_space: str | None

    @property
    def is_10bit(self) -> bool:
        return "10" in self.pix_fmt

    @property
    def is_hdr(self) -> bool:
        return self.color_transfer in {"arib-std-b67", "smpte2084"}


def probe(path: Path) -> VideoInfo:
    require_ffmpeg()
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise MediaError(f"ffprobe 讀不了 {path}：{out.stderr.strip()}")
    data = json.loads(out.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if video is None:
        raise MediaError(f"{path} 裡沒有影像軌")
    if not any(s["codec_type"] == "audio" for s in data["streams"]):
        raise MediaError(f"{path} 裡沒有音軌，無法分析")
    return VideoInfo(
        duration=float(data["format"]["duration"]),
        width=int(video["width"]),
        height=int(video["height"]),
        codec=video["codec_name"],
        pix_fmt=video.get("pix_fmt", ""),
        color_primaries=video.get("color_primaries"),
        color_transfer=video.get("color_transfer"),
        color_space=video.get("color_space"),
    )


def load_audio(path: Path, sample_rate: int = 16000) -> np.ndarray:
    """把影片的音軌解成單聲道 float32 陣列。"""
    require_ffmpeg()
    out = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path),
            "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-",
        ],
        capture_output=True,
    )
    if out.returncode != 0:
        raise MediaError(f"抽取音訊失敗：{out.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(out.stdout, dtype=np.float32)


def cut(
    src: Path,
    dst: Path,
    start: float,
    end: float,
    info: VideoInfo,
    copy: bool = False,
) -> None:
    """剪出 [start, end] 這段。

    copy=True：直接複製串流，很快但起點會對齊到最近的關鍵影格（可能差幾秒）。
    copy=False：用 M2 的硬體編碼器重新編碼，時間精準；10-bit/HDR 會保留。
    """
    require_ffmpeg()
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}"]
    if copy:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    else:
        cmd += ["-c:v", "hevc_videotoolbox", "-tag:v", "hvc1", "-q:v", "65"]
        if info.is_10bit or info.is_hdr:
            cmd += ["-pix_fmt", "p010le", "-profile:v", "main10"]
        for flag, value in (
            ("-color_primaries", info.color_primaries),
            ("-color_trc", info.color_transfer),
            ("-colorspace", info.color_space),
        ):
            if value and value != "unknown":
                cmd += [flag, value]
        cmd += ["-c:a", "aac", "-b:a", "256k"]
    cmd += ["-movflags", "+faststart", str(dst)]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise MediaError(f"輸出 {dst.name} 失敗：{out.stderr.strip()}")
