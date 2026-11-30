"""跟手動標註的標準答案比對，看分段準不準。

標準答案格式（JSON）：
{
  "songs": [
    {"start": "03:12", "end": "07:45", "title": "歌名（可省略）"},
    ...
  ]
}
時間可以寫秒數、"mm:ss" 或 "h:mm:ss"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .timeline import Segment, Timeline, format_time, parse_time


@dataclass
class Match:
    truth: Segment
    pred: Segment | None
    iou: float = 0.0

    @property
    def start_error(self) -> float | None:
        return None if self.pred is None else self.pred.start - self.truth.start

    @property
    def end_error(self) -> float | None:
        return None if self.pred is None else self.pred.end - self.truth.end


@dataclass
class Report:
    matches: list[Match]
    extra: list[Segment] = field(default_factory=list)  # 偵測到但答案裡沒有的歌

    @property
    def found(self) -> int:
        return sum(m.pred is not None for m in self.matches)

    @property
    def missed(self) -> int:
        return len(self.matches) - self.found

    def mean_abs(self, attr: str) -> float | None:
        errs = [abs(getattr(m, attr)) for m in self.matches if m.pred is not None]
        return sum(errs) / len(errs) if errs else None

    def to_text(self) -> str:
        lines = ["#   標準答案                  偵測結果                  起點誤差  終點誤差  IoU"]
        for i, m in enumerate(self.matches, 1):
            t = f"{format_time(m.truth.start)}–{format_time(m.truth.end)}"
            name = f" {m.truth.title}" if m.truth.title else ""
            if m.pred is None:
                lines.append(f"{i:<3} {t:<25} ❌ 沒偵測到{name}")
            else:
                p = f"{format_time(m.pred.start)}–{format_time(m.pred.end)}"
                lines.append(
                    f"{i:<3} {t:<25} {p:<25} {m.start_error:+7.1f}s {m.end_error:+7.1f}s  {m.iou:.2f}{name}"
                )
        for seg in self.extra:
            lines.append(f"    （多出來的）              {format_time(seg.start)}–{format_time(seg.end)}")
        lines.append("")
        lines.append(f"找到 {self.found}/{len(self.matches)} 首，漏掉 {self.missed} 首，多出 {len(self.extra)} 首")
        s, e = self.mean_abs("start_error"), self.mean_abs("end_error")
        if s is not None:
            lines.append(f"平均起點誤差 {s:.1f} 秒，平均終點誤差 {e:.1f} 秒")
        return "\n".join(lines)


def load_ground_truth(path: Path) -> list[Segment]:
    data = json.loads(Path(path).read_text())
    return [
        Segment(kind="song", start=parse_time(s["start"]), end=parse_time(s["end"]), title=s.get("title"))
        for s in data["songs"]
    ]


def iou(a: Segment, b: Segment) -> float:
    inter = max(0.0, min(a.end, b.end) - max(a.start, b.start))
    union = max(a.end, b.end) - min(a.start, b.start)
    return inter / union if union > 0 else 0.0


def evaluate(pred: list[Segment], truth: list[Segment], min_iou: float = 0.5) -> Report:
    """貪婪配對：IoU 最高的先配，每首最多配一次。"""
    pairs = sorted(
        ((iou(t, p), ti, pi) for ti, t in enumerate(truth) for pi, p in enumerate(pred)),
        reverse=True,
    )
    used_t: dict[int, tuple[int, float]] = {}
    used_p: set[int] = set()
    for score, ti, pi in pairs:
        if score < min_iou:
            break
        if ti in used_t or pi in used_p:
            continue
        used_t[ti] = (pi, score)
        used_p.add(pi)
    matches = [
        Match(t, pred[used_t[ti][0]], used_t[ti][1]) if ti in used_t else Match(t, None)
        for ti, t in enumerate(truth)
    ]
    extra = [p for pi, p in enumerate(pred) if pi not in used_p]
    return Report(matches, extra)


def evaluate_files(timeline_path: Path, truth_path: Path) -> Report:
    return evaluate(Timeline.load(timeline_path).songs(), load_ground_truth(truth_path))
