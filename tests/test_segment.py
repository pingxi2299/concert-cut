import numpy as np
import pytest

from concert_cut.classify import FrameScores
from concert_cut.segment import SegmentParams, majority_smooth, segment


def make_scores(pattern):
    """pattern: [(kind, seconds), ...]，kind 是 m(音樂) / s(講話) / c(觀眾聲)"""
    music, speech, crowd = [], [], []
    for kind, secs in pattern:
        for _ in range(secs):
            music.append(0.9 if kind == "m" else 0.05)
            speech.append(0.8 if kind == "s" else 0.05)
            crowd.append(0.8 if kind == "c" else 0.05)
    n = len(music)
    return FrameScores(np.arange(n) + 0.5, np.array(music), np.array(speech), np.array(crowd), 1.0)


def kinds(segs):
    return [(s.kind, s.start, s.end) for s in segs]


def test_basic_concert_structure():
    scores = make_scores([("m", 200), ("c", 8), ("m", 180), ("s", 300), ("m", 240)])
    segs = segment(scores, duration=928)
    assert kinds(segs) == [
        ("song", 0, 200),
        ("other", 200, 208),
        ("song", 208, 388),
        ("mc", 388, 688),
        ("song", 688, 928),
    ]


def test_short_music_is_not_a_song():
    scores = make_scores([("s", 100), ("m", 30), ("s", 100)])
    segs = segment(scores, duration=230, p=SegmentParams(max_mc_gap=0))
    assert [s.kind for s in segs] == ["mc", "other", "mc"]


def test_brief_glitch_inside_song_is_absorbed():
    scores = make_scores([("m", 100), ("s", 2), ("m", 100)])
    segs = segment(scores, duration=202)
    assert kinds(segs) == [("song", 0, 202)]


def test_speech_over_background_music_counts_as_mc():
    n = 120
    scores = FrameScores(np.arange(n) + 0.5, np.full(n, 0.5), np.full(n, 0.7), np.zeros(n), 1.0)
    assert [s.kind for s in segment(scores, duration=n)] == ["mc"]


def test_end_is_clamped_to_duration():
    scores = make_scores([("m", 100)])
    assert segment(scores, duration=99.4)[-1].end == 99.4


def test_majority_smooth_rejects_even_window():
    with pytest.raises(ValueError):
        majority_smooth(np.zeros(5, dtype=np.int8), 4)


def test_custom_min_song():
    scores = make_scores([("m", 45)])
    assert segment(scores, 45, SegmentParams(min_song=30))[0].kind == "song"


def test_long_song_is_split_at_short_gap():
    # 兩首歌中間只停 2 秒 → 會被合成一首 402 秒的歌 → 超過 6 分鐘，在停頓處切開
    scores = make_scores([("m", 200), ("c", 2), ("m", 200)])
    segs = segment(scores, duration=402)
    assert [s.kind for s in segs] == ["song", "song"]
    assert 198 <= segs[0].end <= 204 and segs[1].start == segs[0].end


def test_long_song_without_dip_is_kept():
    # 一整首 7 分鐘、中間沒有任何停頓的歌：找不到明顯低點，不切
    scores = make_scores([("m", 420)])
    assert kinds(segment(scores, duration=420)) == [("song", 0, 420)]


def test_three_merged_songs_split_recursively():
    scores = make_scores([("m", 200), ("c", 2), ("m", 200), ("c", 2), ("m", 200)])
    segs = segment(scores, duration=604)
    assert [s.kind for s in segs] == ["song", "song", "song"]


def test_split_disabled():
    scores = make_scores([("m", 200), ("c", 2), ("m", 200)])
    assert len(segment(scores, 402, SegmentParams(max_song=0))) == 1


def test_normal_length_song_not_split():
    scores = make_scores([("m", 150), ("c", 2), ("m", 150)])  # 合起來 5 分鐘，不超過上限
    assert len(segment(scores, 302)) == 1


def test_short_other_between_mc_becomes_mc():
    # MC 講到一半觀眾歡呼 10 秒 → 整段都是 MC
    scores = make_scores([("s", 60), ("c", 10), ("s", 60)])
    assert kinds(segment(scores, duration=130)) == [("mc", 0, 130)]


def test_long_other_between_mc_is_kept():
    # MC 中間有 2 分鐘的 VCR／換裝 → 不併
    scores = make_scores([("s", 60), ("c", 120), ("s", 60)])
    assert [s.kind for s in segment(scores, duration=240)] == ["mc", "other", "mc"]


def test_other_between_song_and_mc_is_kept():
    scores = make_scores([("m", 120), ("c", 10), ("s", 60)])
    assert [s.kind for s in segment(scores, duration=190)] == ["song", "other", "mc"]


def _scores_from(music, speech, crowd=None):
    n = len(music)
    crowd = np.zeros(n) if crowd is None else np.array(crowd)
    return FrameScores(np.arange(n) + 0.5, np.array(music, float), np.array(speech, float), crowd, 1.0)


def test_quiet_intro_with_screaming_joins_song():
    # MC 60 秒 → 空檔 4 秒 → 前奏 5 秒（音樂 0.3、尖叫被當講話 0.45）→ 歌 120 秒
    music = [0.03] * 60 + [0.1] * 4 + [0.3] * 5 + [0.6] * 120
    speech = [0.7] * 60 + [0.2] * 4 + [0.45] * 5 + [0.05] * 120
    segs = segment(_scores_from(music, speech), duration=189)
    song = [s for s in segs if s.kind == "song"][0]
    assert song.start == 64  # 前奏從 64 秒開始，被補回歌曲
    assert segs[0].kind == "mc" and segs[-1] is song


def test_real_mc_before_song_is_not_eaten():
    music = [0.03] * 60 + [0.6] * 120
    speech = [0.7] * 60 + [0.05] * 120
    segs = segment(_scores_from(music, speech), duration=180)
    assert kinds(segs) == [("mc", 0, 60), ("song", 60, 180)]


def test_extend_is_capped():
    # 很長一段「小聲音樂＋講話」（例如有背景音樂的 MC）：最多只補 20 秒
    music = [0.3] * 100 + [0.6] * 120
    speech = [0.6] * 100 + [0.05] * 120
    segs = segment(_scores_from(music, speech), duration=220)
    assert [(s.kind, s.start) for s in segs] == [("mc", 0), ("song", 80)]


def test_outro_joins_song():
    music = [0.6] * 120 + [0.25] * 6 + [0.03] * 60
    speech = [0.05] * 120 + [0.5] * 6 + [0.7] * 60
    segs = segment(_scores_from(music, speech), duration=186)
    assert kinds(segs) == [("song", 0, 126), ("mc", 126, 186)]
