"""ffmpeg / ffprobe 的薄包裝。"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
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
    rotation: int = 0

    @property
    def display_size(self) -> tuple[int, int]:
        """畫面實際顯示的寬高（手機影片常常是橫的畫面加上旋轉標記）。"""
        if abs(self.rotation) % 180 == 90:
            return self.height, self.width
        return self.width, self.height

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
        rotation=_rotation(video),
    )


def _rotation(stream: dict) -> int:
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            try:
                return int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    try:
        return int(stream.get("tags", {}).get("rotate", 0))
    except (TypeError, ValueError):
        return 0


def load_audio(path: Path, sample_rate: int = 16000) -> np.ndarray:
    """把影片的音軌解成單聲道 float32 陣列。"""
    require_ffmpeg()
    out = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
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
    overlay: Path | None = None,
) -> None:
    """剪出 [start, end] 這段。

    copy=True：直接複製串流，很快但起點會對齊到最近的關鍵影格（可能差幾秒）。
    copy=False：用 M2 的硬體編碼器重新編碼，時間精準；10-bit/HDR 會保留。
    """
    require_ffmpeg()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if copy and overlay:
        raise MediaError("燒字幕需要重新編碼，不能和快速模式（--copy）一起用")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src)]
    if overlay:
        # 字幕圖片清單：用 concat 依時間排好，再疊到畫面上
        cmd += ["-f", "concat", "-safe", "0", "-i", str(overlay)]
        cmd += ["-filter_complex", "[0:v][1:v]overlay=0:0:format=auto:eof_action=pass[v]", "-map", "[v]", "-map", "0:a?"]
    cmd += ["-t", f"{end - start:.3f}"]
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


def extract_wav(path: Path, start: float, duration: float, sample_rate: int = 16000) -> bytes:
    """取出一小段音訊，回傳單聲道 WAV 檔的內容（給 Shazam 用）。

    要先寫進暫存檔：直接輸出到管線時 ffmpeg 無法回填 WAV 標頭的長度，Shazam 會讀不了。
    """
    require_ffmpeg()
    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp) / "clip.wav"
        out = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-i", str(path),
                "-t", f"{duration:.3f}", "-vn", "-ac", "1", "-ar", str(sample_rate), str(dst),
            ],
            capture_output=True,
        )
        if out.returncode != 0 or not dst.exists():
            raise MediaError(f"抽取音訊片段失敗：{out.stderr.decode(errors='replace').strip()}")
        return dst.read_bytes()
