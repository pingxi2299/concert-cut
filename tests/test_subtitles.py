import json
import subprocess

import pytest

from concert_cut import subtitles as S
from concert_cut import translate as T
from concert_cut.burn import build_overlay, render_frame

LRC = """[ar:DAY6]
[00:10.00] 하나 둘 셋 넷
[00:15.00] 우리는 노래해
[00:20.00]
[00:25.00][01:05.00] 오늘 밤 함께해
[00:30.00] 끝까지 가자
"""


def test_parse_lrc_expands_repeats_and_skips_blank():
    lines = S.parse_lyrics(LRC)
    assert [(l.lrc_time, l.text) for l in lines] == [
        (10.0, "하나 둘 셋 넷"), (15.0, "우리는 노래해"), (25.0, "오늘 밤 함께해"),
        (30.0, "끝까지 가자"), (65.0, "오늘 밤 함께해"),
    ]


def test_parse_plain():
    assert [l.lrc_time for l in S.parse_lyrics("a b\n\nc d")] == [None, None]


def test_detect_language():
    assert S.detect_language(S.parse_lyrics("我們一起唱")) == "zh"
    assert S.detect_language(S.parse_lyrics("夜に駆ける")) == "ja"  # 有假名就是日文
    assert S.detect_language(S.parse_lyrics("あなたのことがすきです")) == "ja"
    assert S.detect_language(S.parse_lyrics("하나 둘 셋")) == "ko"


def _words(items):
    return [S.Word(w, s, s + 0.3) for w, s in items]


def test_align_with_offset_and_missing_line():
    # 現場比錄音室晚 7 秒；第二句沒聽清楚
    words = _words([("하나", 17.0), ("둘", 17.4), ("셋", 17.8), ("넷", 18.2),
                    ("오늘", 32.0), ("밤", 32.4), ("함께해", 32.8),
                    ("끝까지", 37.0), ("가자", 37.5)])
    lines = S.parse_lyrics(LRC)
    subs, ratio = S.align(lines, words, song_start=100.0, song_end=300.0)
    starts = {l.text: round(l.start - 100, 1) for l in subs}
    assert starts["하나 둘 셋 넷"] == 17.0
    assert starts["우리는 노래해"] == pytest.approx(22.0, abs=0.6)  # 用公式推算
    assert starts["끝까지 가자"] == 37.0
    assert ratio == pytest.approx(3 / 5)


def test_align_without_any_match_returns_nothing():
    subs, ratio = S.align(S.parse_lyrics(LRC), _words([("전혀", 1.0), ("다른", 2.0)]), 0, 100)
    assert subs == [] and ratio == 0.0


def test_fit_mapping_rejects_outlier():
    a, b, inl = S.fit_mapping([(10, 17), (25, 32), (30, 37), (40, 90)])
    assert a == pytest.approx(1.0, abs=0.01) and b == pytest.approx(7.0, abs=0.1)
    assert sorted(inl) == [0, 1, 2]


def test_to_srt_offsets_and_bilingual():
    lines = [S.SubLine(102.0, 104.5, "하나", "一"), S.SubLine(98.0, 99.0, "밖", None)]
    srt = S.to_srt(lines, clip_start=100.0, clip_end=200.0)
    assert srt == "1\n00:00:02,000 --> 00:00:04,500\n하나\n一\n"


def test_store_replaces_overlapping(tmp_path):
    store = S.SubtitleStore(tmp_path)
    store.put(S.SongSubtitles("song_01", "A", "lrclib", "ko", 0, 100, [S.SubLine(1, 2, "x")]))
    store.put(S.SongSubtitles("song_02", "B", "lrclib", "ko", 100, 200, [S.SubLine(101, 102, "y")]))
    store.put(S.SongSubtitles("song_01", "A2", "lrclib", "ko", 5, 95, [S.SubLine(6, 7, "z")]))
    store.save()
    again = S.SubtitleStore(tmp_path)
    assert [s.title for s in again.songs] == ["A2", "B"]
    assert again.find(0, 100).title == "A2" and again.find(300, 400) is None
    assert [l.text for l in again.lines()] == ["z", "y"]


def test_claude_translator_parses_and_dedupes(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        sent = json.loads(cmd[2].split("\n\n", 1)[1])
        out = json.dumps({"result": "```json\n" + json.dumps([f"譯:{x}" for x in sent], ensure_ascii=False) + "\n```"})
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(T.shutil, "which", lambda n: "/usr/bin/claude")
    monkeypatch.setattr(T.subprocess, "run", fake_run)
    out = T.ClaudeCodeTranslator().translate(["A", "B", "A", ""], "ko")
    assert out == ["譯:A", "譯:B", "譯:A", ""]
    assert len(calls) == 1 and json.loads(calls[0][2].split("\n\n", 1)[1]) == ["A", "B"]


def test_claude_translator_rejects_wrong_count(monkeypatch):
    monkeypatch.setattr(T.shutil, "which", lambda n: "/usr/bin/claude")
    monkeypatch.setattr(T.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, json.dumps({"result": '["只有一句"]'}), ""))
    with pytest.raises(T.TranslateError):
        T.ClaudeCodeTranslator().translate(["A", "B"], "ko")


def test_get_translator_none_when_nothing(monkeypatch):
    monkeypatch.setattr(T.shutil, "which", lambda n: None)
    monkeypatch.delenv("DEEPL_API_KEY", raising=False)
    assert T.get_translator("auto") is None
    assert T.get_translator("none") is None


def test_render_frame_draws_bottom_text():
    img = render_frame(S.SubLine(0, 1, "머리와 심장이 텅 빈", "腦袋和心都空空的"), 540, 960)
    assert img.size == (540, 960)
    box = img.getbbox()
    assert box and box[1] > 960 * 0.6  # 字在下方


def test_build_overlay_timeline(tmp_path):
    lines = [S.SubLine(12, 14, "a", "甲"), S.SubLine(15, 16, "b", None), S.SubLine(50, 60, "c")]
    listing = build_overlay(lines, 10, 20, 320, 240, tmp_path)
    text = listing.read_text()
    durations = [float(l.split()[1]) for l in text.splitlines() if l.startswith("duration")]
    assert sum(durations) == pytest.approx(10.0)  # 剛好填滿這段影片
    assert durations == pytest.approx([2, 2, 1, 1, 4])  # 空、a、空、b、空
    assert build_overlay(lines, 100, 110, 320, 240, tmp_path / "x") is None


def test_repeated_chorus_does_not_confuse_alignment():
    # 副歌（"tomorrow"）在錄音室版出現 3 次；現場整首晚 30 秒
    lrc = "\n".join([
        "[00:20.00] 뭘 해도 똑같고 변함없잖아", "[00:30.00] maybe tomorrow tomorrow",
        "[00:40.00] 시간아 흘러가 이런 날 좀 봐", "[00:50.00] maybe tomorrow tomorrow",
        "[01:00.00] 내일이 오면 오늘보단 나아지겠지", "[01:10.00] maybe tomorrow tomorrow",
    ])
    words = _words([("maybe", 10.0), ("tomorrow", 10.5), ("tomorrow", 11.0),  # 開場觀眾先唱一次副歌
                    ("뭘", 50.0), ("해도", 50.3), ("똑같고", 50.6), ("변함없잖아", 51.0),
                    ("시간아", 70.0), ("흘러가", 70.4), ("이런", 70.8), ("날", 71.0), ("좀", 71.2), ("봐", 71.4),
                    ("maybe", 80.0), ("tomorrow", 80.5), ("tomorrow", 81.0),
                    ("내일이", 90.0), ("오면", 90.4), ("오늘보단", 90.8), ("나아지겠지", 91.3)])
    subs, ratio = S.align(S.parse_lyrics(lrc), words, 0, 200)
    starts = [round(l.start) for l in subs]
    assert starts == [50, 60, 70, 80, 90, 100]  # 每句都是錄音室時間 + 30 秒，不會被開場的副歌拉走
