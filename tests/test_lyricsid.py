from concert_cut import lyricsid as L
from concert_cut.songid import identify
from concert_cut.timeline import Segment, Timeline

LIB = {
    "Congratulations": "축하해요 축하해요 이제 새로운 사람과 행복하길 바라요 congratulations",
    "You Were Beautiful": "예뻤어 날 바라봐 주던 그 눈빛 날 불러 주던 그 목소리 다",
    "Time of Our Life": "한 페이지가 될 수 있게 지금 이 순간을 기억해 time of our life",
}


def test_score_prefers_right_song_despite_mishearing():
    heard = "예뻤어 날 바라봐 주던 그 눈 빛 날 불러주던 목 소리"  # 有斷詞錯誤
    scores = {t: L.score(heard, lyr) for t, lyr in LIB.items()}
    assert max(scores, key=scores.get) == "You Were Beautiful"
    assert scores["You Were Beautiful"] > 0.6


def test_best_match_requires_margin():
    m = L.best_match("예뻤어 날 바라봐 주던 그 눈빛", LIB)
    assert m and m.title == "You Were Beautiful" and m.score - m.runner_up >= L.MIN_MARGIN


def test_best_match_rejects_noise():
    assert L.best_match("음 음 아 아", LIB) is None  # 太短
    assert L.best_match("the quick brown fox jumps over the lazy dog", LIB) is None


def test_hallucinations_removed():
    assert "감사합니다" not in L.clean_transcript("감사합니다 예뻤어")
    assert L.score(L.clean_transcript("다음 영상에서 만나요 감사합니다"), LIB["Congratulations"]) == 0.0


def test_catalog_filters_other_artists_and_instrumentals(monkeypatch):
    fake = {"results": [
        {"artistName": "DAY6", "trackName": "Congratulations"},
        {"artistName": "DAY6", "trackName": "Congratulations (Final Ver.)"},
        {"artistName": "DAY6", "trackName": "Chocolate (Instrumental)"},
        {"artistName": "DAY6 (Even of Day)", "trackName": "Landed"},
        {"artistName": "Someone Else", "trackName": "Other Song"},
    ]}
    monkeypatch.setattr(L, "_get_json", lambda url, timeout=20.0: fake)
    assert L.fetch_catalog("DAY6") == ["Congratulations", "Landed"]


def test_library_uses_cache(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(L, "fetch_catalog", lambda a: calls.append(a) or ["A", "B"])
    monkeypatch.setattr(L, "fetch_lyrics", lambda a, t: "가사" if t == "A" else None)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    assert L.LyricsLibrary("DAY6", cache_dir=tmp_path).load() == {"A": "가사"}
    assert L.LyricsLibrary("DAY6", cache_dir=tmp_path).load() == {"A": "가사"}
    assert calls == ["DAY6"]  # 第二次用快取


class FakeLyrics:
    artist = "DAY6"

    def __init__(self, answers):
        self.answers = list(answers)

    def recognize(self, src, seg):
        title = self.answers.pop(0)
        return L.LyricsMatch(title, 0.8, 0.2) if title else None


def test_identify_order_shazam_lyrics_setlist(monkeypatch):
    from concert_cut import songid
    monkeypatch.setattr(songid.media, "extract_wav", lambda *a, **k: b"RIFF")
    tl = Timeline("/x.mp4", 900, [Segment("song", 0, 200), Segment("song", 200, 400), Segment("song", 400, 600)])
    tl.assign_labels()
    report = identify(tl, ["Congratulations", "You Were Beautiful", "Time of Our Life"], recognizer=None,
                      lyrics_recognizer=FakeLyrics(["You Were Beautiful", None, None]))
    got = [(s.title, s.title_source) for s in tl.songs()]
    # 歌詞認出第 1 首 = 歌單第 2 首 → 錨點；前面 0 首 vs 歌單 1 首對不上；後面 2 vs 1 對不上
    assert got[0] == ("You Were Beautiful", "lyrics")
    assert report.lyrics == 1 and tl.songs()[0].artist == "DAY6"
