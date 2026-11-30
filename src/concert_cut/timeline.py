"""時間軸資料格式：整個工具的唯一資料來源（timeline.json）。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

Kind = Literal["song", "mc", "other"]
TitleSource = Literal["shazam", "lyrics", "setlist", "manual"]
SCHEMA_VERSION = 1


@dataclass
class Segment:
    kind: Kind
    start: float  # 秒
    end: float  # 秒
    label: str = ""  # 例如 song_01、mc_01
    title: str | None = None  # 歌名
    artist: str | None = None  # 歌手（辨識到時填入）
    cover_of: str | None = None  # 翻唱時的原唱
    title_source: TitleSource | None = None  # 歌名從哪來：shazam / lyrics / setlist / manual

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Timeline:
    source: str
    duration: float
    segments: list[Segment] = field(default_factory=list)
    version: int = SCHEMA_VERSION

    def songs(self) -> list[Segment]:
        return [s for s in self.segments if s.kind == "song"]

    def assign_labels(self) -> None:
        """依出現順序給每段編號：song_01、mc_01、other_01……"""
        counters: dict[str, int] = {}
        for seg in self.segments:
            counters[seg.kind] = counters.get(seg.kind, 0) + 1
            seg.label = f"{seg.kind}_{counters[seg.kind]:02d}"

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "source": self.source,
            "duration": round(self.duration, 3),
            "segments": [
                {
                    **asdict(s),
                    "start": round(s.start, 3),
                    "end": round(s.end, 3),
                    "start_hms": format_time(s.start),
                    "end_hms": format_time(s.end),
                }
                for s in self.segments
            ],
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n")

    @classmethod
    def load(cls, path: Path) -> Timeline:
        data = json.loads(Path(path).read_text())
        segments = [
            Segment(
                kind=s["kind"],
                # 使用者可能手改 start_hms/end_hms；以秒數欄位為主，沒有才讀 hms
                start=parse_time(s["start"] if "start" in s else s["start_hms"]),
                end=parse_time(s["end"] if "end" in s else s["end_hms"]),
                label=s.get("label", ""),
                title=s.get("title"),
                artist=s.get("artist"),
                cover_of=s.get("cover_of"),
                title_source=s.get("title_source"),
            )
            for s in data["segments"]
        ]
        return cls(
            source=data["source"],
            duration=float(data["duration"]),
            segments=segments,
            version=data.get("version", SCHEMA_VERSION),
        )


def parse_time(value: str | float | int) -> float:
    """接受秒數，或 "mm:ss"、"hh:mm:ss"（可帶小數）。"""
    if isinstance(value, (int, float)):
        return float(value)
    parts = value.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"看不懂的時間格式：{value!r}")
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def format_time(seconds: float) -> str:
    """秒數 → "h:mm:ss.s"（或不足一小時時 "mm:ss.s"）。"""
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h >= 1:
        return f"{int(h)}:{int(m):02d}:{s:04.1f}"
    return f"{int(m):02d}:{s:04.1f}"
