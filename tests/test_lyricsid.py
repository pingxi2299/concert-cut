import pytest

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
    monkeypatch.setattr(L, "resolve_artist", lambda name: None)
    monkeypatch.setattr(L, "fetch_catalog_ytmusic", lambda name, aliases=None: ([], None))
    monkeypatch.setattr(L, "fetch_catalog", lambda a: calls.append(a) or ["A", "B"])
    monkeypatch.setattr(L, "lookup_lyrics", lambda t, aliases=None, **k: ("가사", "DAY6") if t == "A" else None)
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


def test_build_candidates_uses_library_then_web(monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    looked_up = []

    def fake_lookup(title, artist=None, prefer_script_of=None, aliases=None):
        looked_up.append((title, aliases))
        return ("다른 가사", "Other Band") if title == "Not In Library" and not aliases else None

    monkeypatch.setattr(L, "lookup_lyrics", fake_lookup)
    lyrics, covers = L.build_candidates(
        ["congratulations", "Not In Library", "Missing", "congratulations"], "DAY6", LIB
    )
    assert lyrics == {"congratulations": LIB["Congratulations"], "Not In Library": "다른 가사"}
    assert covers == {"Not In Library": "Other Band"}  # 只用歌名找到別人的版本 → 當成翻唱
    # 歌詞庫有的不上網；沒有的先用歌手找、再只用歌名找；重複的只找一次
    assert looked_up == [("Not In Library", ["DAY6"]), ("Not In Library", None), ("Missing", ["DAY6"]), ("Missing", None)]


class StubTranscriber:
    def __init__(self, text):
        self.text = text

    def transcribe(self, audio):
        return self.text


def _recognizer(monkeypatch, text, candidates, library):
    monkeypatch.setattr(L, "clip_audio", lambda *a: None)
    rec = L.LyricsRecognizer.__new__(L.LyricsRecognizer)
    rec.artist = "DAY6"
    rec.library = library
    rec.candidates = candidates
    rec.candidate_covers = {}
    rec.transcriber = StubTranscriber(text)
    rec.transcripts = {}
    return rec


def test_recognizer_prefers_candidates(monkeypatch):
    rec = _recognizer(monkeypatch, "예뻤어 날 바라봐 주던 그 눈빛", {"예뻤어": LIB["You Were Beautiful"]}, LIB)
    m = rec.recognize(None, Segment("song", 0, 200))
    assert m.title == "예뻤어" and m.from_candidates  # 用使用者寫的歌名


def test_recognizer_falls_back_to_full_library(monkeypatch):
    rec = _recognizer(monkeypatch, "한 페이지가 될 수 있게 지금 이 순간을 기억해", {"예뻤어": LIB["You Were Beautiful"]}, LIB)
    m = rec.recognize(None, Segment("song", 0, 200))
    assert m.title == "Time of Our Life" and not m.from_candidates


def test_unordered_setlist_is_not_filled_by_position(monkeypatch):
    from concert_cut import songid
    monkeypatch.setattr(songid.media, "extract_wav", lambda *a, **k: b"RIFF")
    tl = Timeline("/x.mp4", 600, [Segment("song", 0, 200), Segment("song", 200, 400)])
    tl.assign_labels()
    identify(tl, ["A", "B"], recognizer=None, lyrics_recognizer=FakeLyrics(["B", None]), setlist_ordered=False)
    assert [s.title for s in tl.songs()] == ["B", None]
    identify(tl, ["A", "B"], recognizer=None, lyrics_recognizer=FakeLyrics([None]), setlist_ordered=True)
    assert [s.title for s in tl.songs()] == ["B", None]  # B 是錨點，前後數量對不上 → 不亂填


def _fake_search(table):
    def get(url, timeout=20.0):
        title = __import__("urllib.parse").parse.parse_qs(url.split("?", 1)[1])["track_name"][0]
        return [{"artistName": a, "plainLyrics": "x"} for a in table.get(title, [])]
    return get


def test_infer_artist_picks_dominant(monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "_get_json", _fake_search({
        "Zombie": ["PURPLE KISS", "The Cranberries"],
        "Happy": ["Pharrell", "DAY6"],
        "Congratulations": ["Day6", "Post Malone"],
        "Welcome to the Show": ["DAY6", "DAY6"],
    }))
    assert L.infer_artist(["Zombie", "Happy", "Congratulations", "Welcome to the Show"]) == "DAY6"


def test_infer_artist_gives_up_when_unclear(monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "_get_json", _fake_search({"A": ["X", "Y"], "B": ["Y", "Z"], "C": ["X"]}))
    assert L.infer_artist(["A", "B", "C"]) is None


def test_cover_entry_looks_up_original_artist(monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    calls = []

    def fake_lookup(title, artist=None, prefer_script_of=None, aliases=None):
        calls.append((title, artist))
        return ("나비 가사", "Crying Nut") if (title, artist) == ("Butterfly", "Crying Nut") else None

    monkeypatch.setattr(L, "lookup_lyrics", fake_lookup)
    lyrics, covers = L.build_candidates(["Butterfly - Crying Nut", "Zombie - DAY6"], "DAY6", {"Zombie": "좀비"})
    assert lyrics == {"Butterfly": "나비 가사", "Zombie": "좀비"}
    assert covers == {"Butterfly": "Crying Nut"}  # 原唱寫成這場的歌手 → 不算翻唱
    assert calls == [("Butterfly", "Crying Nut")]  # 有寫原唱就直接找原唱


def test_recognizer_reports_cover(monkeypatch):
    rec = _recognizer(monkeypatch, "예뻤어 날 바라봐 주던 그 눈빛", {"예뻤어": LIB["You Were Beautiful"]}, LIB)
    rec.candidate_covers = {"예뻤어": "Someone"}
    m = rec.recognize(None, Segment("song", 0, 200))
    assert (m.title, m.artist, m.cover_of) == ("예뻤어", "DAY6", "Someone")


def test_cover_falls_back_to_title_only(monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "lookup_lyrics", lambda title, artist=None, prefer_script_of=None, aliases=None: ("가사", "러브홀릭스") if artist is None else None)
    lyrics, covers = L.build_candidates(["Butterfly - Loveholics"], "DAY6", {})
    assert lyrics == {"Butterfly": "가사"} and covers == {"Butterfly": "Loveholics"}


def test_title_only_lookup_prefers_same_script(monkeypatch):
    monkeypatch.setattr(L, "_get_json", lambda url, timeout=20.0: [
        {"artistName": "Crazy Town", "plainLyrics": "Butterfly, butterfly, flying in the sky"},
        {"artistName": "Loveholics", "plainLyrics": "어리석은 세상은 너를 몰라"},
    ])
    assert L.lookup_lyrics("Butterfly", prefer_script_of="러브홀릭스")[1] == "Loveholics"
    assert L.lookup_lyrics("Butterfly")[1] == "Crazy Town"  # 沒有提示時照舊取第一個
    assert L._script("러브홀릭스") == "hangul" and L._script("告五人") == "han" and L._script("あいみょん") == "kana"


def _fake_itunes(monkeypatch, search_results, lookup_results):
    import urllib.parse as up

    def get(url, timeout=20.0):
        q = dict(up.parse_qsl(url.split("?", 1)[1]))
        if "search" in url:
            return {"results": search_results.get((q["term"], q["country"]), [])}
        return {"results": lookup_results.get(q["country"], [])}

    monkeypatch.setattr(L, "_get_json", get)


def test_resolve_artist_any_spelling(monkeypatch):
    _fake_itunes(monkeypatch, {
        ("아이유", "KR"): [{"artistId": 409076743, "artistName": "IU"}],
        ("告五人", "TW"): [{"artistId": 1284151651, "artistName": "告五人"}],
        ("Accusefive", "US"): [{"artistId": 1284151651, "artistName": "告五人"}],
    }, {})
    iu = L.resolve_artist("아이유")
    assert (iu.id, iu.names, iu.store) == (409076743, ["아이유", "IU"], "KR")
    assert L.resolve_artist("告五人").names == ["告五人"]  # 完全一樣的名字
    assert L.resolve_artist("Accusefive").id == 1284151651
    assert L.resolve_artist("沒有這個人") is None


def test_catalog_by_id_cleans_titles(monkeypatch):
    _fake_itunes(monkeypatch, {}, {"TW": [
        {"wrapperType": "artist", "artistId": 1},
        {"wrapperType": "track", "artistId": 1, "trackName": "好不容易 (《華燈初上》片尾曲)"},
        {"wrapperType": "track", "artistId": 1, "trackName": "好不容易"},
        {"wrapperType": "track", "artistId": 1, "trackName": "愛人錯過 (Instrumental)"},
        {"wrapperType": "track", "artistId": 2, "trackName": "別人的歌"},
    ]})
    assert L.fetch_catalog_by_id(L.ArtistInfo(1, ["告五人"], "TW")) == ["好不容易"]


@pytest.mark.parametrize("name,aliases,ok", [
    ("IU (아이유)", ["아이유"], True),
    ("IU (아이유)", ["IU"], True),
    ("Agust D, IU", ["IU"], True),
    ("Julius", ["IU"], False),  # 短名字要整個詞相符
    ("DAY6 (데이식스)", ["DAY6"], True),
    ("告五人", ["Accusefive", "告五人"], True),
    ("Crazy Town", ["Loveholics"], False),
])
def test_artist_matches(name, aliases, ok):
    assert L.artist_matches(name, aliases) is ok


def test_same_song_under_two_titles_is_not_ambiguous():
    lib = dict(LIB)
    lib["예뻤어"] = LIB["You Were Beautiful"] + " (Korean title)"
    m = L.best_match("예뻤어 날 바라봐 주던 그 눈빛 날 불러 주던", lib)
    assert m is not None and m.title in ("You Were Beautiful", "예뻤어")


def test_library_merges_ytmusic(tmp_path, monkeypatch):
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    monkeypatch.setattr(L, "resolve_artist", lambda name: L.ArtistInfo(1, ["落日飛車", "Sunset Rollercoaster"], "TW"))
    monkeypatch.setattr(L, "fetch_catalog_by_id", lambda info: ["My Jinji", "Candy Wrapper"])
    monkeypatch.setattr(L, "fetch_catalog_ytmusic", lambda name, aliases=None: (["My Jinji", "Vanilla Villa"], "落日飛車"))
    looked = []
    monkeypatch.setattr(L, "lookup_lyrics", lambda t, aliases=None, **k: looked.append(t) or ("lyrics", "x"))
    lib = L.LyricsLibrary("落日飛車", cache_dir=tmp_path).load()
    assert sorted(lib) == ["Candy Wrapper", "My Jinji", "Vanilla Villa"]  # 合併、去重
    assert sorted(looked) == sorted(lib)


def test_ytmusic_failure_is_harmless(monkeypatch):
    import sys
    import types

    broken = types.ModuleType("ytmusicapi")

    class Boom:
        def __init__(self):
            raise RuntimeError("API changed")

    broken.YTMusic = Boom
    monkeypatch.setitem(sys.modules, "ytmusicapi", broken)
    assert L.fetch_catalog_ytmusic("DAY6") == ([], None)


def test_merge_titles():
    assert L.merge_titles(["Zombie", "HAPPY"], ["happy", "Welcome to the Show"]) == ["HAPPY", "Welcome to the Show", "Zombie"]
