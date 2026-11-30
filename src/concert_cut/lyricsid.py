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


_STORE_FOR_SCRIPT = {"hangul": "KR", "kana": "JP", "han": "TW", "latin": "US"}


@dataclass
class ArtistInfo:
    id: int
    names: list[str]  # 這位歌手的各種寫法（使用者輸入的、iTunes 上的）
    store: str  # 用哪個地區的 iTunes 查歌曲清單


def resolve_artist(name: str) -> ArtistInfo | None:
    """不管輸入中文、韓文、日文還是英文，都找出 iTunes 上的同一位歌手。

    先到跟輸入文字相符的地區搜尋（韓文 → 韓國區、中文 → 台灣區……），再試其他地區；
    名字完全一樣的優先，不然取該地區的第一個結果。
    """
    name = name.strip()
    primary = _STORE_FOR_SCRIPT.get(_script(name) or "latin", "US")
    stores = [primary] + [s for s in ("US", "KR", "JP", "TW") if s != primary]
    fallback: tuple[dict, str] | None = None
    for store in stores:
        try:
            results = _get_json(
                "https://itunes.apple.com/search?"
                + urllib.parse.urlencode({"term": name, "entity": "musicArtist", "limit": 5, "country": store})
            ).get("results", [])
        except Exception:
            continue
        for r in results:
            if _norm_name(r.get("artistName", "")) == _norm_name(name):
                return _artist_info(r, name, store)
        if results and fallback is None:
            fallback = (results[0], store)
    return _artist_info(*fallback[:1], name, fallback[1]) if fallback else None


def _artist_info(result: dict, typed: str, store: str) -> ArtistInfo:
    names = list(dict.fromkeys(n for n in (typed.strip(), result.get("artistName", "").strip()) if n))
    return ArtistInfo(id=int(result["artistId"]), names=names, store=store)


def fetch_catalog_by_id(info: ArtistInfo) -> list[str]:
    """用 iTunes 歌手編號抓歌名（不受歌手名稱寫法影響）；合併輸入語言的地區和美國區。"""
    titles: dict[str, str] = {}
    for store in dict.fromkeys((info.store, "US")):
        try:
            results = _get_json(
                f"https://itunes.apple.com/lookup?id={info.id}&entity=song&limit=200&country={store}"
            ).get("results", [])
        except Exception:
            continue
        for r in results:
            if r.get("wrapperType") != "track" or r.get("artistId") != info.id:
                continue
            title = _clean_title(r.get("trackName", ""))
            if title and not _SKIP_TITLE.search(r.get("trackName", "")):
                titles.setdefault(_norm_name(title) or title, title)
    return sorted(titles.values())


_PARENS = re.compile(r"\s*[(\[（【《][^()\[\]（）【】《》]*[)\]）】》]\s*")  # 最內層的一組括號


def _clean_title(title: str) -> str:
    """去掉「(feat. …)」「(《某某》片尾曲)」之類的括號說明（包含括號裡還有括號）。"""
    cleaned = title
    while True:
        new = _PARENS.sub(" ", cleaned)
        if new == cleaned:
            break
        cleaned = new
    return " ".join(cleaned.split()) or title.strip()


YTMUSIC_TIMEOUT = 30.0


def fetch_catalog_ytmusic(name: str, aliases: list[str] | None = None) -> tuple[list[str], str | None]:
    """從 YouTube Music 取得歌手的歌名（非官方 API，失敗就回傳空清單，不影響其他來源）。

    回傳 (歌名清單, YouTube Music 上的歌手名稱)。
    """
    from concurrent.futures import ThreadPoolExecutor

    def work() -> tuple[list[str], str | None]:
        from ytmusicapi import YTMusic

        yt = YTMusic()
        results = yt.search(name, filter="artists", limit=5) or []
        if not results:
            return [], None
        wanted = aliases or [name]
        pick = next(
            (r for r in results if artist_matches(r.get("artist", ""), wanted)
             or any(artist_matches(a, [r.get("artist", "")]) for a in wanted)),
            None,
        )
        if pick is None:
            if aliases:  # iTunes 已經認出是誰，YouTube Music 卻找不到同一位：寧可不用
                return [], None
            pick = results[0]
        artist = yt.get_artist(pick["browseId"])
        songs = artist.get("songs") or {}
        if songs.get("browseId"):
            tracks = yt.get_playlist(songs["browseId"], limit=None).get("tracks", [])
        else:
            tracks = songs.get("results", [])
        titles = {}
        for t in tracks:
            title = _clean_title(t.get("title") or "")
            if title and not _SKIP_TITLE.search(t.get("title") or ""):
                titles.setdefault(_norm_name(title) or title, title)
        return sorted(titles.values()), pick.get("artist")

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(work).result(timeout=YTMUSIC_TIMEOUT)
    except Exception:
        return [], None
    finally:
        pool.shutdown(wait=False)


def merge_titles(*lists: list[str]) -> list[str]:
    merged: dict[str, str] = {}
    for titles in lists:
        for t in titles:
            merged.setdefault(_norm_name(t) or t, t)
    return sorted(merged.values())


def artist_matches(name: str, aliases: list[str]) -> bool:
    """name（例如「IU (아이유)」）是不是 aliases 裡的任何一種寫法。"""
    norm = _norm_name(name)
    tokens = {_norm_name(t) for t in re.split(r"[\s,&/()（）\[\]·・]+", name) if t}
    for alias in aliases:
        a = _norm_name(alias)
        if not a:
            continue
        if len(a) <= 3:  # 很短的名字（IU）要整個詞相符，避免 Julius 也算
            if a in tokens:
                return True
        elif a in norm:
            return True
    return False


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


def _script(text: str) -> str | None:
    """粗略判斷文字主要是哪種文字：hangul / kana / han / latin。"""
    counts = {"hangul": 0, "kana": 0, "han": 0, "latin": 0}
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3 or 0x1100 <= o <= 0x11FF:
            counts["hangul"] += 1
        elif 0x3040 <= o <= 0x30FF:
            counts["kana"] += 1
        elif 0x4E00 <= o <= 0x9FFF:
            counts["han"] += 1
        elif ch.isascii() and ch.isalpha():
            counts["latin"] += 1
    best = max(counts, key=counts.get)
    return best if counts[best] else None


def lookup_lyrics(
    title: str,
    artist: str | None = None,
    prefer_script_of: str | None = None,
    aliases: list[str] | None = None,
) -> tuple[str, str] | None:
    """從 LRCLIB 抓純文字歌詞，回傳 (歌詞, 歌手)；找不到回傳 None。

    沒給歌手時只用歌名搜尋：如果有 prefer_script_of（例如原唱的名字是韓文），
    優先挑歌詞是同一種文字的版本，避免抓到同名的別首歌；不然取第一個。
    """
    names = aliases or ([artist] if artist else [])
    titles = list(dict.fromkeys([title, _clean_title(title)]))
    if names:
        for t in titles:
            for name in names:
                try:
                    results = _get_json(
                        "https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": t, "artist_name": name})
                    )
                except Exception:
                    continue
                for r in results:
                    if r.get("plainLyrics") and artist_matches(r.get("artistName", ""), names):
                        return r["plainLyrics"], r.get("artistName") or name
        return None
    for t in titles:
        try:
            results = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": t}))
        except Exception:
            continue
        hits = [r for r in results if r.get("plainLyrics")]
        if not hits:
            continue
        script = _script(prefer_script_of) if prefer_script_of else None
        if script and script != "latin":
            hits = [r for r in hits if _script(r["plainLyrics"]) == script] or hits
        return hits[0]["plainLyrics"], hits[0].get("artistName") or ""
    return None


def infer_artist(titles: list[str], log: Log = lambda _: None) -> str | None:
    """沒給歌手時，從候選歌名推測：哪個歌手出現在最多首歌的搜尋結果裡。

    至少要出現在 2 首、而且是第二名的 2 倍以上，才算有把握。
    """
    from collections import Counter

    per_title: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    for title in dict.fromkeys(titles):
        try:
            results = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title}))
        except Exception:
            continue
        seen = set()
        for r in results:
            name = (r.get("artistName") or "").strip()
            key = _norm_name(name)
            if not key or not r.get("plainLyrics") or key in seen:
                continue
            seen.add(key)
            spellings.setdefault(key, Counter())[name] += 1
        per_title.update(seen)
        time.sleep(0.15)
    ranked = per_title.most_common(2)
    if not ranked:
        return None
    (best, n1), n2 = ranked[0], (ranked[1][1] if len(ranked) > 1 else 0)
    if n1 >= 2 and n1 >= 2 * n2:
        name = spellings[best].most_common(1)[0][0]
        log(f"推測歌手是 {name}（出現在 {n1} 首歌的搜尋結果裡）")
        return name
    log("推測不出歌手：只用歌名找歌詞，可能抓到同名的其他歌。建議填上歌手")
    return None


def fetch_lyrics(artist: str, title: str) -> str | None:
    found = lookup_lyrics(title, artist)
    return found[0] if found else None


def _norm_name(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


def cached_aliases(artist: str, cache_dir: Path = CACHE_DIR) -> list[str]:
    """歌詞快取裡存的這位歌手的各種寫法；沒有快取就只有原本的名字。"""
    path = cache_dir / f"{_norm_name(artist) or 'unknown'}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("aliases") or [artist]
    except Exception:
        return [artist]


class LyricsLibrary:
    """一位歌手的 {歌名: 歌詞}，存在 ~/.cache/concert-cut/lyrics/ 下，避免每次重抓。"""

    CACHE_VERSION = 2

    def __init__(self, artist: str, cache_dir: Path = CACHE_DIR) -> None:
        self.artist = artist.strip()
        self.path = cache_dir / f"{_norm_name(self.artist) or 'unknown'}.json"
        self.lyrics: dict[str, str | None] = {}
        self.aliases: list[str] = [self.artist]

    def load(self, log: Log = lambda _: None, progress=lambda *_: None, max_age_days: float = 30) -> dict[str, str]:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            fresh = time.time() - data.get("fetched", 0) < max_age_days * 86400
            if fresh and data.get("version") == self.CACHE_VERSION:
                self.lyrics = data["lyrics"]
                self.aliases = data.get("aliases") or [self.artist]
                found = {t: l for t, l in self.lyrics.items() if l}
                log(f"使用快取的 {self.artist} 歌詞：{len(found)} 首")
                return found
        log(f"抓 {self.artist} 的歌曲清單……")
        info = resolve_artist(self.artist)
        if info:
            self.aliases = info.names
            if len(info.names) > 1:
                log(f"找到歌手：{' / '.join(info.names)}")
            itunes = fetch_catalog_by_id(info)
        else:
            itunes = fetch_catalog(self.artist)
        # YouTube Music 補上 iTunes 沒有的歌（非官方 API；失敗就只用 iTunes）
        yt_titles, yt_artist = fetch_catalog_ytmusic(self.artist, self.aliases if info else None)
        if yt_artist and not artist_matches(yt_artist, self.aliases):
            self.aliases = [*self.aliases, yt_artist]
        titles = merge_titles(itunes, yt_titles)
        extra = len(titles) - len(itunes)
        log(
            f"找到 {len(titles)} 首（iTunes {len(itunes)} 首"
            + (f"，YouTube Music 多補 {extra} 首" if extra > 0 else "")
            + "），下載歌詞中（只有第一次會比較久）……"
        )
        for n, title in enumerate(titles, 1):
            progress(n - 1, len(titles), title)
            found = lookup_lyrics(title, aliases=self.aliases)
            self.lyrics[title] = found[0] if found else None
            time.sleep(0.15)
        progress(len(titles), len(titles), "完成")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "version": self.CACHE_VERSION, "artist": self.artist, "aliases": self.aliases,
                    "fetched": time.time(), "lyrics": self.lyrics,
                },
                ensure_ascii=False,
            ),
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
    artist: str | None = None
    from_candidates: bool = False
    cover_of: str | None = None


def same_song(a: str, b: str) -> bool:
    """兩份歌詞幾乎一樣（同一首歌的不同版本、不同語言的歌名）。"""
    ba, bb = bigrams(a), bigrams(b)
    if not ba or not bb:
        return False
    return len(ba & bb) / min(len(ba), len(bb)) >= 0.8


def best_match(transcript: str, library: dict[str, str]) -> LyricsMatch | None:
    transcript = clean_transcript(transcript)
    ranked = sorted(((score(transcript, lyr), title) for title, lyr in library.items()), reverse=True)
    if not ranked:
        return None
    s1, title = ranked[0]
    # 第二名要是「另一首歌」：同一首歌換個歌名（예뻤어 / You Were Beautiful）不算
    s2 = next((sc for sc, t in ranked[1:] if not same_song(library[t], library[title])), 0.0)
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


def build_candidates(
    candidates: list[str],
    artist: str | None,
    library: dict[str, str],
    log: Log = lambda _: None,
    aliases: list[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """候選歌單 → ({歌名: 歌詞}, {歌名: 原唱})。

    歌名用使用者寫的拼法。寫成「歌名 - 原唱」的翻唱歌，直接用原唱找歌詞；
    其他的先查這位歌手的歌詞庫，沒有再上網用「歌手＋歌名」、最後只用歌名找。
    只用歌名找到別的歌手的版本時，也當成翻唱，記下原唱。
    """
    from .songid import similar, split_entry

    lyrics: dict[str, str] = {}
    covers: dict[str, str] = {}
    missing: list[str] = []
    performer = aliases or ([artist] if artist else [])
    for entry in dict.fromkeys(candidates):  # 去掉重複（安可可能唱兩次）
        title, original = split_entry(entry)
        if original and performer and artist_matches(original, performer):
            original = None  # 寫的「原唱」就是這場的歌手：不是翻唱
        if original:
            # 原唱名字的寫法可能和資料庫不同（例如英文 vs 韓文），找不到就只用歌名再找一次
            found = lookup_lyrics(title, original) or lookup_lyrics(title, prefer_script_of=original)
            if found:
                lyrics[title], covers[title] = found[0], original  # 顯示用使用者寫的原唱
            else:
                missing.append(entry)
            time.sleep(0.15)
            continue
        hit = next((lyr for t, lyr in library.items() if similar(title, t)), None)
        if hit:
            lyrics[title] = hit
            continue
        found = (lookup_lyrics(title, aliases=performer) if performer else None) or lookup_lyrics(title)
        if found:
            lyrics[title] = found[0]
            if performer and not artist_matches(found[1], performer):
                covers[title] = found[1]
        else:
            missing.append(entry)
        time.sleep(0.15)
    log(f"候選歌單：{len(lyrics)} 首有歌詞" + (f"，找不到歌詞：{'、'.join(missing)}" if missing else ""))
    return lyrics, covers


class LyricsRecognizer:
    """給 songid.identify 用：輸入一首歌的段落，回傳比對結果或 None。

    有候選歌單時先只在候選裡找（比較準）；候選裡沒有明確答案，再找歌手的全部歌曲。
    """

    def __init__(
        self,
        artist: str | None = None,
        candidates: list[str] | None = None,
        log: Log = lambda _: None,
        progress=lambda *_: None,
    ) -> None:
        self.artist = (artist or "").strip() or None
        if not self.artist and candidates:
            from .songid import split_entry

            self.artist = infer_artist([split_entry(c)[0] for c in candidates if not split_entry(c)[1]], log=log)
        self.aliases: list[str] = [self.artist] if self.artist else []
        self.library: dict[str, str] = {}
        if self.artist:
            lib = LyricsLibrary(self.artist)
            self.library = lib.load(log=log, progress=progress)
            self.aliases = lib.aliases
        self.candidates, self.candidate_covers = (
            build_candidates(candidates, self.artist, self.library, log, aliases=self.aliases)
            if candidates else ({}, {})
        )
        self.transcriber = WhisperTranscriber() if (self.library or self.candidates) else None
        self.transcripts: dict[str, str] = {}

    def recognize(self, src: Path, seg: Segment) -> LyricsMatch | None:
        if self.transcriber is None:
            return None
        text = transcribe_song(src, seg, self.transcriber)
        self.transcripts[seg.label] = text
        if self.candidates:
            m = best_match(text, self.candidates)
            if m:
                m.artist = self.artist
                m.cover_of = self.candidate_covers.get(m.title)
                m.from_candidates = True
                return m
        if self.library:
            m = best_match(text, self.library)
            if m:
                m.artist = self.artist
                return m
        return None
