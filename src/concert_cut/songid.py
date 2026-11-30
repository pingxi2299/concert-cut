"""辨識歌名：Shazam 多數決 → 歌詞比對（知道歌手時）→ 歌單對應 → 保留流水號（song_01）。

Shazam 用的是非官方 API（shazamio），只會送出音訊指紋，不會上傳音訊本身。
可以用 online=False 完全不連網，只用歌單。
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Protocol

from . import media
from .timeline import Segment, Timeline

CLIP_SECONDS = 12.0
SAMPLES_PER_SONG = 3
REQUEST_TIMEOUT = 15.0  # 每次辨識最多等幾秒（Shazam 偶爾會卡很久）
REQUEST_GAP = 0.8  # 兩次請求之間的間隔，避免被擋


@dataclass
class Track:
    key: str
    title: str
    artist: str | None = None


class Recognizer(Protocol):
    def recognize(self, wav: bytes) -> Track | None: ...


class RecognizerUnavailable(RuntimeError):
    """連不上辨識服務（沒網路、被擋、服務掛掉）。"""


class ShazamRecognizer:
    def __init__(self, timeout: float = REQUEST_TIMEOUT, gap: float = REQUEST_GAP) -> None:
        from shazamio import Shazam
        from shazamio.client import ExponentialRetry, HTTPClient

        # shazamio 預設失敗會重試 20 次、越等越久，一次請求可能卡半分鐘；這裡只重試 2 次
        self._http = HTTPClient(retry_options=ExponentialRetry(attempts=2, start_timeout=0.5, max_timeout=2.0))
        self._shazam = Shazam(http_client=self._http)
        self._loop = asyncio.new_event_loop()
        self._timeout = timeout
        self._gap = gap
        self._first = True
        self.failures = 0

    def recognize(self, wav: bytes) -> Track | None:
        if not self._first:
            self._loop.run_until_complete(asyncio.sleep(self._gap))
        self._first = False
        try:
            out = self._loop.run_until_complete(
                asyncio.wait_for(self._shazam.recognize(wav), self._timeout)
            )
        except Exception:  # 逾時、網路錯誤、被擋：這一段當作沒認出來
            self.failures += 1
            return None
        track = (out or {}).get("track")
        if not track:
            return None
        return Track(key=str(track.get("key")), title=track.get("title", "").strip(), artist=track.get("subtitle"))

    def close(self) -> None:
        try:
            self._loop.run_until_complete(self._http.close())
        except Exception:
            pass
        self._loop.close()


# ---------------------------------------------------------------- Shazam 多數決


def sample_times(seg: Segment, n: int = SAMPLES_PER_SONG, clip: float = CLIP_SECONDS) -> list[float]:
    """在歌曲中段平均取 n 個片段的起點（避開頭尾的歡呼與 MC）。"""
    usable = seg.duration - clip
    if usable <= 0:
        return [seg.start]
    if n == 1:
        return [seg.start + usable * 0.5]
    lo, hi = 0.25, 0.75
    return [seg.start + usable * (lo + (hi - lo) * i / (n - 1)) for i in range(n)]


def vote(results: list[Track | None]) -> Track | None:
    """多數決：至少 2 段一致；或只有 1 段認出來、其他段都沒結果。"""
    found = [r for r in results if r is not None]
    if not found:
        return None
    counts = Counter(r.key for r in found)
    (best_key, best), *rest = counts.most_common()
    if best >= 2 and (not rest or rest[0][1] < best):
        return next(r for r in found if r.key == best_key)
    if best == 1 and len(found) == 1:
        return found[0]
    return None  # 每段結果都不同：不確定，寧可不填


def recognize_song(src: Path, seg: Segment, recognizer: Recognizer, n: int = SAMPLES_PER_SONG) -> Track | None:
    results = []
    for t in sample_times(seg, n):
        wav = media.extract_wav(src, t, CLIP_SECONDS)
        results.append(recognizer.recognize(wav))
    return vote(results)


# ---------------------------------------------------------------- 歌單


_NUMBERING = re.compile(r"^\s*(?:\d{1,3}\s*[.)、:：-]\s*|\d{1,3}\s+)")
_BRACKETS = re.compile(r"[\(\[（【][^\)\]）】]*[\)\]）】]")


def parse_setlist(text: str) -> list[str]:
    """每行一首；忽略空行和 # 開頭的註解；去掉開頭的編號（1. / 01 / 1) …）。"""
    songs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = _NUMBERING.sub("", line).strip()
        if line:
            songs.append(line)
    return songs


_COVER_SEP = re.compile(r"\s+[-–—/]\s+")


def split_entry(entry: str) -> tuple[str, str | None]:
    """歌單的一行 → (歌名, 原唱)。翻唱可以寫成「歌名 - 原唱」（破折號前後要有空白）。"""
    parts = _COVER_SEP.split(entry.strip(), maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        return parts[0].strip(), parts[1].strip()
    return entry.strip(), None


def normalize(title: str) -> str:
    title = unicodedata.normalize("NFKC", title).lower()
    title = _BRACKETS.sub("", title)  # 去掉 (Korean Ver.)、[Live] 之類
    return "".join(ch for ch in title if ch.isalnum())


def similar(a: str, b: str) -> bool:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    if len(na) >= 3 and len(nb) >= 3 and (na in nb or nb in na):
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.75


def align_setlist(titles: list[str | None], setlist: list[str]) -> tuple[list[str | None], bool]:
    """把歌單填進還沒有歌名的歌。

    已有歌名、且對得上歌單某一首的歌當作「錨點」（順序要一致）。兩個錨點之間，
    偵測到的歌數 == 歌單的歌數時，才依順序填入；數量對不上的區間不填。
    回傳 (每首歌從歌單填入的歌名或 None, 是否整份歌單都對上了)。
    """
    anchors: list[tuple[int, int]] = []
    last_j = -1
    for i, title in enumerate(titles):
        if not title:
            continue
        for j in range(last_j + 1, len(setlist)):
            if similar(title, split_entry(setlist[j])[0]):
                anchors.append((i, j))
                last_j = j
                break

    fills: list[str | None] = [None] * len(titles)
    all_matched = True
    bounds = [(-1, -1), *anchors, (len(titles), len(setlist))]
    for (i0, j0), (i1, j1) in zip(bounds, bounds[1:]):
        n_songs, n_list = i1 - i0 - 1, j1 - j0 - 1
        if n_songs == 0 and n_list == 0:
            continue
        if n_songs != n_list:
            all_matched = False
            continue
        for k in range(n_songs):
            i = i0 + 1 + k
            if not titles[i]:
                fills[i] = setlist[j0 + 1 + k]
    return fills, all_matched


# ---------------------------------------------------------------- 整體流程


@dataclass
class IdentifyReport:
    total: int = 0
    kept: int = 0  # 原本就有歌名（手動輸入等），沒動
    shazam: int = 0
    lyrics: int = 0
    setlist: int = 0
    missing: list[str] = field(default_factory=list)  # 還是沒有歌名的 label
    setlist_mismatch: bool = False  # 歌單和偵測到的歌對不太上
    online_failed: bool = False  # Shazam 完全連不上

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    def summary(self) -> str:
        parts = [f"共 {self.total} 首"]
        if self.shazam:
            parts.append(f"Shazam 認出 {self.shazam} 首")
        if self.lyrics:
            parts.append(f"歌詞比對認出 {self.lyrics} 首")
        if self.setlist:
            parts.append(f"歌單填入 {self.setlist} 首")
        if self.kept:
            parts.append(f"保留原本的歌名 {self.kept} 首")
        if self.missing:
            parts.append(f"還有 {len(self.missing)} 首沒有歌名")
        return "，".join(parts)


Log = Callable[[str], None]
Progress = Callable[[int, int, str], None]


def identify(
    timeline: Timeline,
    setlist: list[str] | None = None,
    recognizer: Recognizer | None = None,
    overwrite: bool = False,
    lyrics_recognizer=None,
    setlist_ordered: bool = True,
    log: Log = lambda _: None,
    progress: Progress = lambda *_: None,
) -> IdentifyReport:
    """直接修改 timeline 的歌曲段落。

    recognizer：Shazam（None = 不用）；lyrics_recognizer：歌詞比對（None = 不用）。
    setlist_ordered：歌單是否照演出順序；是的話，認不出來的歌會依順序從歌單填入，
    不是的話歌單只當歌詞比對的候選。
    """
    songs = timeline.songs()
    report = IdentifyReport(total=len(songs))
    src = Path(timeline.source)

    def keep(seg: Segment) -> bool:
        # 沒標來源但有歌名 = 使用者自己打的
        return bool(seg.title) and not overwrite and seg.title_source in (None, "manual")

    if overwrite:
        for seg in songs:
            if seg.title_source in ("shazam", "lyrics", "setlist"):
                seg.title = seg.artist = seg.title_source = seg.cover_of = None
    for seg in songs:
        if keep(seg):
            seg.title_source = "manual"
            report.kept += 1
        elif seg.title_source in ("shazam", "lyrics", "setlist") and seg.title:
            report.kept += 1  # 上次辨識過的結果，沒要求覆蓋就保留

    todo = [seg for seg in songs if not seg.title]
    if recognizer is not None and todo:
        log(f"用 Shazam 辨識 {len(todo)} 首歌（每首取 {SAMPLES_PER_SONG} 段）……")
        for n, seg in enumerate(todo, 1):
            progress(n - 1, len(todo), seg.label)
            track = recognize_song(src, seg, recognizer)
            if track:
                seg.title, seg.artist, seg.title_source = track.title, track.artist, "shazam"
                report.shazam += 1
                log(f"  {seg.label} → {track.title}" + (f" — {track.artist}" if track.artist else ""))
            else:
                log(f"  {seg.label} → 沒認出來")
        progress(len(todo), len(todo), "完成")
        failures = getattr(recognizer, "failures", 0)
        if failures and failures >= len(todo) * SAMPLES_PER_SONG:
            report.online_failed = True
            log("⚠️ 完全連不上 Shazam（沒網路或被暫時擋掉），請稍後再試或提供歌單")

    todo = [seg for seg in songs if not seg.title]
    if lyrics_recognizer is not None and todo:
        log(f"用歌詞比對辨識 {len(todo)} 首歌（Whisper 聽寫，每首約 20–60 秒）……")
        for n, seg in enumerate(todo, 1):
            progress(n - 1, len(todo), seg.label)
            match = lyrics_recognizer.recognize(src, seg)
            if match:
                artist = getattr(match, "artist", None) or lyrics_recognizer.artist
                seg.title, seg.artist, seg.title_source = match.title, artist, "lyrics"
                seg.cover_of = getattr(match, "cover_of", None)
                report.lyrics += 1
                where = "候選歌單" if getattr(match, "from_candidates", False) else "全部歌曲"
                cover = f"，原唱 {seg.cover_of}" if seg.cover_of else ""
                log(f"  {seg.label} → {match.title}（相似度 {match.score:.0%}，{where}{cover}）")
            else:
                log(f"  {seg.label} → 沒有明確對上的歌")
        progress(len(todo), len(todo), "完成")

    if setlist and setlist_ordered:
        fills, ok = align_setlist([s.title for s in songs], setlist)
        for seg, title in zip(songs, fills):
            if title and not seg.title:
                name, original = split_entry(title)
                performer = getattr(lyrics_recognizer, "artist", None)
                seg.title, seg.artist, seg.title_source, seg.cover_of = name, performer, "setlist", original
                report.setlist += 1
        report.setlist_mismatch = not ok
        if not ok:
            log(f"⚠️ 歌單有 {len(setlist)} 首、偵測到 {len(songs)} 首，部分對不上；對不上的地方沒有填")

    report.missing = [s.label for s in songs if not s.title]
    log(report.summary())
    return report


def load_setlist_file(path: Path) -> list[str]:
    return parse_setlist(Path(path).read_text(encoding="utf-8"))
