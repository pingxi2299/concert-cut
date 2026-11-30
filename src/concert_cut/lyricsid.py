"""用歌詞辨識歌名：知道是誰的演唱會時，比 Shazam 更適合現場版。

1. 從 iTunes 取得這位歌手的歌曲清單，再從 LRCLIB 抓每首歌的歌詞（存在本機快取）
2. 用 Whisper（mlx-whisper，在本機執行）聽出每首歌其中幾段在唱什麼
3. 跟候選歌詞比對字元片段的重疊程度，最像、而且明顯比第二名像的就是答案

現場版的編曲、速度都可能不同，但歌詞通常一樣；候選只限一位歌手的歌，
所以 Whisper 聽錯一些字也還認得出來。
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import media
from .timeline import Segment

USER_AGENT = "concert-cut (https://github.com/pingxi2299/concert-cut)"
CACHE_DIR = Path.home() / ".cache" / "concert-cut" / "lyrics"
WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
CLIP_SECONDS = 30.0  # Whisper 一次處理 30 秒
CLIP_POSITIONS = (0.35, 0.6)  # 在歌曲的哪些位置取片段
MIN_SCORE = 0.25  # 最像的那首至少要有這麼多重疊
MIN_MARGIN = 0.06  # 而且要比第二名高出這麼多
_SKIP_TITLE = re.compile(r"\b(inst\.?|instrumental|mr|off ?vocal|karaoke)\b", re.I)

Log = Callable[[str], None]


# ---------------------------------------------------------------- 網路


def _get_json(url: str, timeout: float = 20.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_catalog(artist: str) -> list[str]:
    """從 iTunes 取得歌手的歌名（去掉伴奏版、重複的版本）。"""
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": artist, "entity": "song", "limit": 200}
    )
    results = _get_json(url).get("results", [])
    want = _norm_name(artist)
    titles: dict[str, str] = {}
    for r in results:
        if want not in _norm_name(r.get("artistName", "")):
            continue
        title = r.get("trackName", "").strip()
        if not title or _SKIP_TITLE.search(title):
            continue
        titles.setdefault(_norm_name(re.sub(r"\(.*?\)", "", title)) or title, title)
    return sorted(titles.values())


def fetch_lyrics(artist: str, title: str) -> str | None:
    """從 LRCLIB 抓純文字歌詞；找不到回傳 None。"""
    url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title, "artist_name": artist})
    try:
        results = _get_json(url)
    except Exception:
        return None
    want = _norm_name(artist)
    for r in results:
        if r.get("plainLyrics") and want in _norm_name(r.get("artistName", "")):
            return r["plainLyrics"]
    return None


def _norm_name(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


class LyricsLibrary:
    """一位歌手的 {歌名: 歌詞}，存在 ~/.cache/concert-cut/lyrics/ 下，避免每次重抓。"""

    def __init__(self, artist: str, cache_dir: Path = CACHE_DIR) -> None:
        self.artist = artist.strip()
        self.path = cache_dir / f"{_norm_name(self.artist) or 'unknown'}.json"
        self.lyrics: dict[str, str | None] = {}

    def load(self, log: Log = lambda _: None, progress=lambda *_: None, max_age_days: float = 30) -> dict[str, str]:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if time.time() - data.get("fetched", 0) < max_age_days * 86400:
                self.lyrics = data["lyrics"]
                found = {t: l for t, l in self.lyrics.items() if l}
                log(f"使用快取的 {self.artist} 歌詞：{len(found)} 首")
                return found
        log(f"抓 {self.artist} 的歌曲清單……")
        titles = fetch_catalog(self.artist)
        log(f"找到 {len(titles)} 首，下載歌詞中（只有第一次會比較久）……")
        for n, title in enumerate(titles, 1):
            progress(n - 1, len(titles), title)
            self.lyrics[title] = fetch_lyrics(self.artist, title)
            time.sleep(0.15)
        progress(len(titles), len(titles), "完成")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"artist": self.artist, "fetched": time.time(), "lyrics": self.lyrics}, ensure_ascii=False),
            encoding="utf-8",
        )
        found = {t: l for t, l in self.lyrics.items() if l}
        log(f"有歌詞的歌：{len(found)} 首")
        return found


# ---------------------------------------------------------------- 比對


# Whisper 在吵雜環境常見的「幻覺」句子：不是真的在唱，直接拿掉
_HALLUCINATIONS = [
    "다음 영상에서 만나요", "감사합니다", "시청해주셔서", "구독과 좋아요",
    "ご視聴ありがとうございました", "チャンネル登録",
    "謝謝觀看", "谢谢观看", "請不吝點贊", "订阅",
    "thank you for watching", "thanks for watching", "subscribe",
]


def clean_transcript(text: str) -> str:
    for h in _HALLUCINATIONS:
        text = re.sub(re.escape(h), " ", text, flags=re.I)
    return text


def _chars(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(ch for ch in text if ch.isalnum())


def bigrams(text: str) -> set[str]:
    s = _chars(text)
    return {s[i : i + 2] for i in range(len(s) - 1)}


def score(transcript: str, lyrics: str) -> float:
    """聽寫內容的字元片段，有多少比例出現在這首歌的歌詞裡（0–1）。"""
    t = bigrams(transcript)
    if len(t) < 6:  # 聽寫內容太少，不判斷
        return 0.0
    return len(t & bigrams(lyrics)) / len(t)


@dataclass
class LyricsMatch:
    title: str
    score: float
    runner_up: float


def best_match(transcript: str, library: dict[str, str]) -> LyricsMatch | None:
    transcript = clean_transcript(transcript)
    ranked = sorted(((score(transcript, lyr), title) for title, lyr in library.items()), reverse=True)
    if not ranked:
        return None
    (s1, title), s2 = ranked[0], ranked[1][0] if len(ranked) > 1 else 0.0
    if s1 >= MIN_SCORE and s1 - s2 >= MIN_MARGIN:
        return LyricsMatch(title, s1, s2)
    return None


# ---------------------------------------------------------------- 聽寫


class WhisperTranscriber:
    def __init__(self, model: str = WHISPER_MODEL) -> None:
        import mlx_whisper  # 延後載入

        self._whisper = mlx_whisper
        self.model = model

    def transcribe(self, audio: np.ndarray) -> str:
        result = self._whisper.transcribe(
            audio,
            path_or_hf_repo=self.model,
            condition_on_previous_text=False,  # 避免一句幻覺一路傳染下去
            verbose=None,
        )
        return result.get("text", "")


def clip_audio(src: Path, start: float, duration: float) -> np.ndarray:
    import io
    import wave

    with wave.open(io.BytesIO(media.extract_wav(src, start, duration))) as w:
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_song(src: Path, seg: Segment, transcriber: WhisperTranscriber) -> str:
    usable = max(0.0, seg.duration - CLIP_SECONDS)
    texts = []
    for frac in CLIP_POSITIONS:
        start = seg.start + usable * frac
        texts.append(transcriber.transcribe(clip_audio(src, start, min(CLIP_SECONDS, seg.duration))))
    return " ".join(texts)


class LyricsRecognizer:
    """給 songid.identify 用：輸入一首歌的段落，回傳 (歌名, 分數) 或 None。"""

    def __init__(self, artist: str, log: Log = lambda _: None, progress=lambda *_: None) -> None:
        self.artist = artist
        self.library = LyricsLibrary(artist).load(log=log, progress=progress)
        self.transcriber = WhisperTranscriber() if self.library else None
        self.transcripts: dict[str, str] = {}

    def recognize(self, src: Path, seg: Segment) -> LyricsMatch | None:
        if not self.library or self.transcriber is None:
            return None
        text = transcribe_song(src, seg, self.transcriber)
        self.transcripts[seg.label] = text
        return best_match(text, self.library)
