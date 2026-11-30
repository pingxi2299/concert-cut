import pytest

from concert_cut.timeline import Segment, Timeline, format_time, parse_time


@pytest.mark.parametrize(
    "text,expected",
    [("90", 90), (90, 90), ("1:30", 90), ("01:02:03", 3723), ("1:02:03.5", 3723.5), (" 2:00 ", 120)],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


def test_parse_time_rejects_garbage():
    with pytest.raises(ValueError):
        parse_time("1:2:3:4")


def test_format_time():
    assert format_time(75.25) == "01:15.2"
    assert format_time(3723.5) == "1:02:03.5"


def test_roundtrip_and_labels(tmp_path):
    tl = Timeline(
        source="/x/concert.mp4",
        duration=500,
        segments=[Segment("song", 0, 200), Segment("mc", 200, 300),
                  Segment("song", 300, 500, title="Hello", artist="IU", title_source="shazam")],
    )
    tl.assign_labels()
    assert [s.label for s in tl.segments] == ["song_01", "mc_01", "song_02"]
    path = tmp_path / "timeline.json"
    tl.save(path)
    loaded = Timeline.load(path)
    assert loaded.segments[2].title == "Hello"
    assert (loaded.segments[2].artist, loaded.segments[2].title_source) == ("IU", "shazam")
    assert [(s.kind, s.start, s.end) for s in loaded.segments] == [(s.kind, s.start, s.end) for s in tl.segments]
    assert len(loaded.songs()) == 2


def test_cli_requires_artist(tmp_path, capsys):
    from concert_cut.cli import main

    assert main(["analyze", str(tmp_path / "x.mp4")]) == 2
    assert "--artist" in capsys.readouterr().err
