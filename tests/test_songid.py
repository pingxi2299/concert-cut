import pytest

from concert_cut import songid
from concert_cut.songid import Track, align_setlist, identify, parse_setlist, sample_times, similar, vote
from concert_cut.timeline import Segment, Timeline

A = Track("1", "Love wins all", "IU")
B = Track("2", "Shopper", "IU")


def test_vote_majority():
    assert vote([A, A, None]) == A
    assert vote([A, A, B]) == A


def test_vote_single_hit_is_accepted():
    assert vote([None, A, None]) == A


def test_vote_conflict_is_rejected():
    assert vote([A, B, None]) is None
    assert vote([None, None, None]) is None


def test_sample_times_avoid_edges():
    times = sample_times(Segment("song", 100, 300))
    assert len(times) == 3 and all(100 + 40 < t < 300 - 40 for t in times)
    assert sample_times(Segment("song", 0, 8)) == [0]


def test_parse_setlist():
    text = """
    # 2024 台北場
    1. Love wins all
    02 Shopper
    3) Holssi
    Blueming
    """
    assert parse_setlist(text) == ["Love wins all", "Shopper", "Holssi", "Blueming"]


@pytest.mark.parametrize("a,b", [
    ("Love wins all", "LOVE WINS ALL"),
    ("Shopper", "Shopper (Live)"),
    ("밤편지 (Through the Night)", "밤편지"),
    ("Blueming", "Bluming"),
])
def test_similar(a, b):
    assert similar(a, b)


def test_not_similar():
    assert not similar("Shopper", "Love wins all")
    assert not similar("", "x")


def test_align_positional_when_counts_match():
    fills, ok = align_setlist([None, None, None], ["A", "B", "C"])
    assert fills == ["A", "B", "C"] and ok


def test_align_uses_anchors_around_missed_song():
    # 偵測漏了一首（歌單 5 首、偵測 4 首）；Shazam 認出第 3 首 = 歌單第 4 首
    titles = [None, None, "Dee", None]
    fills, ok = align_setlist(titles, ["Aaa", "Bbb", "Ccc", "Dee", "Eee"])
    # 錨點前：偵測 2 首 vs 歌單 3 首 → 對不上，不填；錨點後：1 vs 1 → 填
    assert fills == [None, None, None, "Eee"]
    assert not ok


def test_align_keeps_existing_titles():
    fills, ok = align_setlist(["Aaa", None, "Ccc"], ["Aaa", "Bbb", "Ccc"])
    assert fills == [None, "Bbb", None] and ok


class FakeRecognizer:
    def __init__(self, answers):
        self.answers = answers  # 依呼叫順序回傳
        self.calls = 0
        self.failures = 0

    def recognize(self, wav):
        ans = self.answers[self.calls] if self.calls < len(self.answers) else None
        self.calls += 1
        return ans


@pytest.fixture
def timeline(monkeypatch):
    monkeypatch.setattr(songid.media, "extract_wav", lambda *a, **k: b"RIFF")
    tl = Timeline(
        source="/x.mp4",
        duration=1000,
        segments=[
            Segment("song", 0, 200),
            Segment("mc", 200, 300),
            Segment("song", 300, 500),
            Segment("song", 500, 700, title="我自己打的", title_source=None),
        ],
    )
    tl.assign_labels()
    return tl


def test_identify_shazam_then_setlist(timeline):
    rec = FakeRecognizer([A, A, None, None, None, None])  # 第 1 首認出、第 2 首沒有
    report = identify(timeline, ["Love wins all", "Shopper", "我自己打的"], rec)
    songs = timeline.songs()
    assert (songs[0].title, songs[0].artist, songs[0].title_source) == ("Love wins all", "IU", "shazam")
    assert (songs[1].title, songs[1].title_source) == ("Shopper", "setlist")
    assert (songs[2].title, songs[2].title_source) == ("我自己打的", "manual")
    assert rec.calls == 6  # 手動輸入的那首不會送去辨識
    assert report.shazam == 1 and report.setlist == 1 and report.kept == 1 and not report.missing


def test_identify_offline_reports_missing(timeline):
    report = identify(timeline, None, None)
    assert report.missing == ["song_01", "song_02"]


def test_identify_detects_total_failure(timeline):
    rec = FakeRecognizer([])
    rec.failures = 6
    report = identify(timeline, None, rec)
    assert report.online_failed


def test_overwrite_redoes_auto_titles_but_keeps_manual(timeline):
    identify(timeline, None, FakeRecognizer([A] * 6))
    rec = FakeRecognizer([B] * 6)
    identify(timeline, None, rec, overwrite=True)
    titles = [s.title for s in timeline.songs()]
    assert titles == ["Shopper", "Shopper", "我自己打的"]


@pytest.mark.parametrize("entry,expected", [
    ("Butterfly - Crying Nut", ("Butterfly", "Crying Nut")),
    ("Butterfly – Crying Nut", ("Butterfly", "Crying Nut")),
    ("Butterfly / Crying Nut", ("Butterfly", "Crying Nut")),
    ("HOT-ISSUE", ("HOT-ISSUE", None)),  # 沒有空白的連字號是歌名的一部分
    ("Zombie", ("Zombie", None)),
])
def test_split_entry(entry, expected):
    assert songid.split_entry(entry) == expected


def test_setlist_fill_with_cover(timeline):
    identify(timeline, ["Love wins all", "Butterfly - Crying Nut", "我自己打的"], None)
    song = timeline.songs()[1]
    assert (song.title, song.cover_of, song.title_source) == ("Butterfly", "Crying Nut", "setlist")


def test_cover_entry_anchors_by_title(timeline):
    timeline.songs()[0].title = "Butterfly"
    timeline.songs()[0].title_source = "manual"
    fills, ok = align_setlist(["Butterfly", None, "我自己打的"], ["Butterfly - Crying Nut", "Shopper", "我自己打的"])
    assert fills == [None, "Shopper", None] and ok
