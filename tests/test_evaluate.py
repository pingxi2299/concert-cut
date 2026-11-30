import json

from concert_cut.evaluate import evaluate, load_ground_truth
from concert_cut.render import safe_name, song_filename
from concert_cut.timeline import Segment


def song(a, b, title=None):
    return Segment("song", a, b, title=title)


def test_perfect_match():
    truth = [song(0, 100), song(200, 300)]
    report = evaluate([song(0, 100), song(200, 300)], truth)
    assert report.found == 2 and report.missed == 0 and not report.extra
    assert report.mean_abs("start_error") == 0


def test_missed_and_extra():
    truth = [song(0, 100), song(200, 300)]
    report = evaluate([song(2, 98), song(500, 600)], truth)
    assert report.found == 1 and report.missed == 1
    assert report.extra[0].start == 500
    assert report.matches[0].start_error == 2
    assert report.matches[0].end_error == -2
    assert "找到 1/2 首" in report.to_text()


def test_two_songs_merged_counts_once():
    # 兩首歌連在一起被偵測成一首：只能配到其中一首
    report = evaluate([song(0, 300)], [song(0, 100), song(100, 200), song(200, 300)])
    assert report.found == 0  # 三首被併成一首：每首 IoU 只有 0.33 → 都不算
    report = evaluate([song(0, 200)], [song(0, 150), song(150, 200)])
    assert report.found == 1


def test_load_ground_truth(tmp_path):
    p = tmp_path / "gt.json"
    p.write_text(json.dumps({"songs": [{"start": "1:00", "end": "4:30", "title": "A"}]}, ensure_ascii=False))
    gt = load_ground_truth(p)
    assert (gt[0].start, gt[0].end, gt[0].title) == (60, 270, "A")


def test_filenames():
    assert safe_name('a/b:c?"d') == "a_b_c_d"
    assert song_filename(3, Segment("song", 0, 1, label="song_03")) == "03_song_03.mp4"
    assert song_filename(1, Segment("song", 0, 1, title="Love/Dive")) == "01_Love_Dive.mp4"
