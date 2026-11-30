"""歌詞字幕：抓有時間的歌詞 → 對齊到現場版 → 翻譯 → 輸出 .srt / 燒進影片。

對齊的做法：
1. 用 Whisper 聽出整首歌，取得每個字的時間
2. 每一句歌詞去聽寫內容裡找「最像的位置」，挑出彼此順序一致、分數夠高的當「錨點」
3. 有 LRC 時間（錄音室版）時，用錨點算出「現場時間 = a × 錄音室時間 + b」
   （現場的前奏長短、速度快慢都會反映在 a、b 上），沒對到的句子用這個公式推算
4. 沒有 LRC 時間時，錨點之間的句子依字數比例內插
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

MIN_LINE_SCORE = 0.45  # 一句歌詞和聽寫內容的相似度要到這個程度才算錨點
INLIER_SECONDS = 2.5  # 錨點和推算時間差在這個範圍內，才算吻合
MAX_LINE_SECONDS = 8.0  # 一句字幕最長顯示幾秒


@dataclass
class LyricLine:
    text: str
    lrc_time: float | None = None  # 錄音室版的時間（秒），沒有就是 None


@dataclass
class SubLine:
    start: float  # 影片中的絕對時間（秒）
    end: float
    text: str
    translation: str | None = None
    anchored: bool = False  # 是不是直接對到聽寫內容（否則是推算的）


@dataclass
class SongSubtitles:
    label: str
    title: str | None
    source: str  # lrclib / file / whisper
    language: str | None  # ko / ja / zh / en
    start: float = 0.0  # 這首歌在影片中的範圍
    end: float = 0.0
    lines: list[SubLine] = field(default_factory=list)
    anchored_ratio: float = 0.0
    translator: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> SongSubtitles:
        lines = [SubLine(**l) for l in d.get("lines", [])]
        return cls(**{**d, "lines": lines})

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> SongSubtitles:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------- 歌詞格式

_LRC_TIME = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
_LRC_TAG = re.compile(r"^\[[a-zA-Z]+:.*\]$")  # [ar:…] [ti:…] 之類的標頭


def parse_lyrics(text: str) -> list[LyricLine]:
    """LRC（[mm:ss.xx] 歌詞）或純文字歌詞 → 句子清單；空行、標頭會被略過。"""
    lines: list[LyricLine] = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw or _LRC_TAG.match(raw):
            continue
        times = [int(m) * 60 + float(s) for m, s in _LRC_TIME.findall(raw)]
        body = _LRC_TIME.sub("", raw).strip()
        if not body:
            continue
        if times:
            lines += [LyricLine(body, t) for t in times]  # 同一句可能標了好幾個時間（副歌重複）
        else:
            lines.append(LyricLine(body))
    if any(l.lrc_time is not None for l in lines):
        lines.sort(key=lambda l: (l.lrc_time is None, l.lrc_time or 0))
    return lines


def detect_language(lines: list[LyricLine]) -> str | None:
    counts = {"ko": 0, "ja": 0, "zh": 0, "en": 0}
    for line in lines:
        for ch in line.text:
            o = ord(ch)
            if 0xAC00 <= o <= 0xD7A3:
                counts["ko"] += 1
            elif 0x3040 <= o <= 0x30FF:
                counts["ja"] += 1
            elif 0x4E00 <= o <= 0x9FFF:
                counts["zh"] += 1
            elif ch.isascii() and ch.isalpha():
                counts["en"] += 1
    if counts["ja"] >= 5:  # 日文歌也有很多漢字：有假名就是日文
        return "ja"
    best = max(counts, key=counts.get)
    return best if counts[best] else None


# ---------------------------------------------------------------- 對齊


def _chars(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(ch for ch in text if ch.isalnum())


def _bigrams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


@dataclass
class Word:
    text: str
    start: float
    end: float


def transcript_stream(words: list[Word]) -> tuple[str, list[float]]:
    """聽寫的字 → (連在一起的字元, 每個字元的時間)。"""
    chars: list[str] = []
    times: list[float] = []
    for w in words:
        c = _chars(w.text)
        if not c:
            continue
        step = (w.end - w.start) / max(len(c), 1)
        for k, ch in enumerate(c):
            chars.append(ch)
            times.append(w.start + k * step)
    return "".join(chars), times


def candidates_for_line(
    line: str,
    stream: str,
    times: list[float],
    top: int = 6,
    min_score: float = MIN_LINE_SCORE,
    near: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """在聽寫內容裡找跟這句歌詞最像的幾個位置 → [(分數, 時間)]。

    near=(開始, 結束) 時只在這個時間範圍裡找（第二輪用，可以放寬分數門檻）。
    """
    target = _chars(line)
    tb = _bigrams(target)
    n = len(target)
    if n < 2 or len(stream) < 2:
        return []
    window = max(2, int(n * 1.3))
    found: list[tuple[float, float, int]] = []
    for i in range(0, max(1, len(stream) - n // 2), max(1, n // 4)):
        piece = stream[i : i + window]
        sc = len(tb & _bigrams(piece)) / len(tb)
        if near and not (near[0] <= times[i] <= near[1] + n / 3):
            continue
        if sc >= min_score:
            # 時間取窗口裡第一個對上歌詞的位置，而不是窗口開頭（歌詞可能在窗口後段才出現）
            k = next((k for k in range(len(piece) - 1) if piece[k : k + 2] in tb), 0)
            found.append((sc, times[i + k], i + k))
    found.sort(reverse=True)
    picked: list[tuple[float, float]] = []
    for sc, t, i in found:  # 同一個位置附近只留最好的
        if all(abs(t - pt) > 2.0 for _, pt in picked):
            picked.append((sc, t))
        if len(picked) >= top:
            break
    return picked


def pick_anchors(cands: list[list[tuple[float, float]]]) -> dict[int, float]:
    """每句最多挑一個位置，時間要隨句子順序遞增，總分最高（動態規劃）。"""
    nodes = [(i, sc, t) for i, cs in enumerate(cands) for sc, t in cs]
    nodes.sort(key=lambda x: (x[0], x[2]))
    best = [sc for _, sc, _ in nodes]
    prev = [-1] * len(nodes)
    for b in range(len(nodes)):
        ib, _, tb = nodes[b]
        for a in range(b):
            ia, _, ta = nodes[a]
            if ia < ib and ta < tb and best[a] + nodes[b][1] > best[b]:
                best[b] = best[a] + nodes[b][1]
                prev[b] = a
    if not nodes:
        return {}
    k = max(range(len(nodes)), key=lambda j: best[j])
    anchors: dict[int, float] = {}
    while k != -1:
        anchors[nodes[k][0]] = nodes[k][2]
        k = prev[k]
    return anchors


def fit_from_candidates(lines: list[LyricLine], cands: list[list[tuple[float, float]]]) -> tuple[float, float] | None:
    """用「所有句子的所有可能位置」找最多句子吻合的公式（現場 = a × 錄音室 + b）。

    副歌重複時同一句會出現在好幾個地方，所以不先挑位置，而是看哪個公式能讓最多句子
    在附近找得到對應，這樣比較不會被重複的句子帶偏。
    """
    pts = [(lines[i].lrc_time, t, sc, i) for i, cs in enumerate(cands) for sc, t in cs]
    if not pts:
        return None
    models = {(1.0, round(t - st, 2)) for st, t, _, _ in pts}
    strong = [p for p in pts if p[2] >= 0.55] or pts
    for p in strong:
        for q in strong:
            if q[3] > p[3] and q[0] - p[0] >= 10:
                a = (q[1] - p[1]) / (q[0] - p[0])
                if 0.85 <= a <= 1.15:
                    models.add((round(a, 3), round(p[1] - a * p[0], 2)))

    def support(model: tuple[float, float]) -> float:
        a, b = model
        total = 0.0
        for i, cs in enumerate(cands):
            pred = a * lines[i].lrc_time + b
            total += max((sc for sc, t in cs if abs(t - pred) <= INLIER_SECONDS), default=0.0)
        return total

    best = max(models, key=support)
    return best if support(best) > 0 else None


def fit_mapping(pairs: list[tuple[float, float]]) -> tuple[float, float, list[int]]:
    """錨點 (錄音室時間, 現場時間) → 現場 = a × 錄音室 + b；挑吻合錨點最多的組合。"""
    if not pairs:
        return 1.0, 0.0, []
    best: tuple[int, float, float, float, list[int]] | None = None
    models = [(1.0, live - studio) for studio, live in pairs]  # 只有位移
    for i in range(len(pairs)):
        for j in range(i + 1, len(pairs)):
            (s1, l1), (s2, l2) = pairs[i], pairs[j]
            if abs(s2 - s1) < 5:
                continue
            a = (l2 - l1) / (s2 - s1)
            if 0.85 <= a <= 1.15:  # 現場速度不會差太多
                models.append((a, l1 - a * s1))
    for a, b in models:
        inl = [k for k, (s, l) in enumerate(pairs) if abs(a * s + b - l) <= INLIER_SECONDS]
        err = sum(abs(a * pairs[k][0] + b - pairs[k][1]) for k in inl)
        key = (len(inl), -err)
        if best is None or key > (best[0], -best[1]):
            best = (len(inl), err, a, b, inl)
    _, _, a, b, inl = best
    if len(inl) >= 2:  # 用全部吻合的錨點重算一次（最小平方法）
        xs = [pairs[k][0] for k in inl]
        ys = [pairs[k][1] for k in inl]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        var = sum((x - mx) ** 2 for x in xs)
        if var > 25:
            a2 = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var
            if 0.85 <= a2 <= 1.15:
                a, b = a2, my - a2 * mx
    return a, b, inl


def align(
    lines: list[LyricLine], words: list[Word], song_start: float, song_end: float
) -> tuple[list[SubLine], float]:
    """歌詞句子 + 聽寫（時間是相對歌曲開頭的秒數）→ 字幕（影片的絕對時間）、錨點比例。"""
    if not lines:
        return [], 0.0
    stream, times = transcript_stream(words)
    cands = [candidates_for_line(l.text, stream, times) for l in lines]
    anchors = pick_anchors(cands)
    has_lrc = all(l.lrc_time is not None for l in lines)
    starts: list[float | None] = [None] * len(lines)
    anchored = [False] * len(lines)

    model = fit_from_candidates(lines, cands) if has_lrc else None
    if model:
        a, b = model
        # 第一輪：每句挑最接近公式預測、分數最高的位置
        good: dict[int, float] = {}
        for i, cs in enumerate(cands):
            pred = a * lines[i].lrc_time + b
            near = [(sc, t) for sc, t in cs if abs(t - pred) <= INLIER_SECONDS]
            if near:
                good[i] = max(near)[1]
        # 用這些錨點重算公式，第二輪在預測時間附近放寬標準再找一次
        a, b, _ = fit_mapping([(lines[i].lrc_time, t) for i, t in sorted(good.items())])
        for i, line in enumerate(lines):
            if i in good:
                continue
            pred = a * line.lrc_time + b
            cs = candidates_for_line(line.text, stream, times, min_score=0.3, near=(pred - 3.0, pred + 3.0))
            if cs:
                good[i] = max(cs)[1]
        for i, line in enumerate(lines):
            pred = a * line.lrc_time + b
            if i in good and abs(good[i] - pred) <= INLIER_SECONDS + 1.0:
                starts[i], anchored[i] = good[i], True
            else:
                starts[i] = pred
        for i in range(1, len(lines)):  # 時間不能倒退
            if starts[i] < starts[i - 1] + 0.2 and not (anchored[i] and not anchored[i - 1]):
                starts[i] = starts[i - 1] + 0.2
    elif anchors:
        known = sorted(anchors.items())
        for i, t in known:
            starts[i], anchored[i] = t, True
        sizes = [max(len(_chars(l.text)), 1) for l in lines]
        cps = _chars_per_second(known, sizes)
        for i in range(len(lines)):  # 錨點之間依字數比例內插、頭尾外推
            if starts[i] is not None:
                continue
            before = max((k for k in anchors if k < i), default=None)
            after = min((k for k in anchors if k > i), default=None)
            if before is not None and after is not None:
                span = sum(sizes[before:after])
                frac = sum(sizes[before:i]) / span
                starts[i] = anchors[before] + frac * (anchors[after] - anchors[before])
            elif before is not None:
                starts[i] = anchors[before] + sum(sizes[before:i]) / cps
            else:
                starts[i] = anchors[after] - sum(sizes[i:after]) / cps
    else:
        return [], 0.0

    out: list[SubLine] = []
    for i, line in enumerate(lines):
        s = starts[i]
        nxt = next((starts[k] for k in range(i + 1, len(lines)) if starts[k] is not None and starts[k] > s), None)
        e = min(nxt - 0.05 if nxt else s + 4.0, s + MAX_LINE_SECONDS)
        s_abs, e_abs = song_start + s, song_start + e
        if e_abs <= song_start or s_abs >= song_end:
            continue  # 落在歌曲外面（例如現場沒唱的段落）
        out.append(SubLine(max(s_abs, song_start), min(e_abs, song_end), line.text, anchored=anchored[i]))
    ratio = sum(anchored) / len(lines)
    return out, ratio


def _chars_per_second(known: list[tuple[int, float]], sizes: list[int]) -> float:
    if len(known) >= 2:
        (i0, t0), (i1, t1) = known[0], known[-1]
        if t1 > t0:
            return max(2.0, sum(sizes[i0:i1]) / (t1 - t0))
    return 5.0


# ---------------------------------------------------------------- 輸出


def _srt_time(t: float) -> str:
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(lines: list[SubLine], clip_start: float, clip_end: float) -> str:
    """把影片絕對時間的字幕，轉成某段輸出影片（從 clip_start 開始）用的 .srt。原文在上、中文在下。"""
    blocks = []
    n = 0
    for line in lines:
        if line.end <= clip_start or line.start >= clip_end:
            continue
        n += 1
        text = line.text if not line.translation else f"{line.text}\n{line.translation}"
        start = max(line.start, clip_start) - clip_start
        end = min(line.end, clip_end) - clip_start
        blocks.append(f"{n}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(blocks)


# ---------------------------------------------------------------- 儲存


class SubtitleStore:
    """專案裡所有歌的字幕，存在 subtitles.json。

    用時間範圍（不是 song_01 這種編號）來找對應的歌：在網頁上切開、合併段落後編號會變，
    但時間不會。
    """

    def __init__(self, project: Path) -> None:
        self.path = project / "subtitles.json"
        self.songs: list[SongSubtitles] = []
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.songs = [SongSubtitles.from_dict(d) for d in data.get("songs", [])]

    def save(self) -> None:
        self.songs.sort(key=lambda s: s.start)
        self.path.write_text(
            json.dumps({"songs": [s.to_dict() for s in self.songs]}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    def find(self, start: float, end: float) -> SongSubtitles | None:
        """和這段時間重疊一半以上的字幕。"""
        for song in self.songs:
            overlap = min(song.end, end) - max(song.start, start)
            if overlap > 0.5 * min(song.end - song.start, end - start):
                return song
        return None

    def put(self, song: SongSubtitles) -> None:
        self.songs = [
            s for s in self.songs if min(s.end, song.end) - max(s.start, song.start) <= 0
        ]
        self.songs.append(song)

    def remove(self, start: float, end: float) -> None:
        self.songs = [s for s in self.songs if min(s.end, end) - max(s.start, start) <= 0]

    def lines(self) -> list[SubLine]:
        return sorted((l for s in self.songs for l in s.lines), key=lambda l: l.start)


# ---------------------------------------------------------------- 取得歌詞


def fetch_synced_lyrics(title: str, aliases: list[str], cover_of: str | None = None) -> tuple[str, bool] | None:
    """從 LRCLIB 找歌詞：優先有時間戳記的版本。回傳 (歌詞文字, 是否有時間)。"""
    import urllib.parse

    from .lyricsid import _clean_title, _get_json, artist_matches

    names = [cover_of] if cover_of else list(aliases)
    plain: str | None = None
    for t in dict.fromkeys([title, _clean_title(title)]):
        for name in names or [""]:
            params = {"track_name": t}
            if name:
                params["artist_name"] = name
            try:
                results = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode(params))
            except Exception:
                continue
            for r in results:
                if names and not artist_matches(r.get("artistName", ""), names):
                    continue
                if r.get("syncedLyrics"):
                    return r["syncedLyrics"], True
                if r.get("plainLyrics") and plain is None:
                    plain = r["plainLyrics"]
    return (plain, False) if plain else None


def find_user_lyrics(project: Path, label: str, title: str | None) -> str | None:
    """使用者自己放的歌詞檔：專案資料夾的 lyrics/ 底下，檔名用 song_01 或歌名，.lrc 或 .txt。"""
    from .render import safe_name

    folder = project / "lyrics"
    if not folder.is_dir():
        return None
    names = [label] + ([title, safe_name(title)] if title else [])
    for name in names:
        for ext in (".lrc", ".txt"):
            path = folder / f"{name}{ext}"
            if path.is_file():
                return path.read_text(encoding="utf-8")
    return None


# ---------------------------------------------------------------- 聽寫


def transcribe_words(audio, language: str | None, model: str) -> tuple[list[Word], list[dict]]:
    """Whisper 聽寫整首歌，回傳 (每個字和時間, 每段的文字和時間)。時間相對於 audio 開頭。"""
    import mlx_whisper

    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=model,
        condition_on_previous_text=False,
        word_timestamps=True,
        language=language if language in ("ko", "ja", "zh", "en") else None,
        verbose=None,
    )
    words: list[Word] = []
    segments: list[dict] = []
    for seg in result.get("segments", []):
        segments.append({"start": seg["start"], "end": seg["end"], "text": seg["text"].strip()})
        for w in seg.get("words", []):
            words.append(Word(w["word"], float(w["start"]), float(w["end"])))
    return words, segments
