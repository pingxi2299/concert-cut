import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from concert_cut.timeline import Segment, Timeline
from concert_cut.web.server import create_app

H = {"x-concert-cut": "1"}


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "show.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=180x320:r=15:d=12",
         "-f", "lavfi", "-i", "sine=d=12", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True,
    )
    return path


@pytest.fixture
def client(tmp_path, video):
    tl = Timeline(
        source=str(video),
        duration=12.0,
        segments=[Segment("song", 0, 5), Segment("mc", 5, 8), Segment("song", 8, 12)],
    )
    tl.assign_labels()
    tl.save(tmp_path / "out" / "show" / "timeline.json")
    return TestClient(create_app(tmp_path / "out"))


def test_list_and_get(client):
    projects = client.get("/api/projects").json()
    assert [p["name"] for p in projects] == ["show"]
    assert projects[0]["songs"] == 2 and projects[0]["source_exists"]
    data = client.get("/api/projects/show").json()
    assert [s["label"] for s in data["segments"]] == ["song_01", "mc_01", "song_02"]
    assert data["outputs"] == [False, False, False]


def test_frontend_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "concert-cut" in r.text
    assert client.get("/app.js").status_code == 200


def test_write_requires_header(client):
    body = {"segments": [{"kind": "song", "start": 0, "end": 12}]}
    assert client.put("/api/projects/show/timeline", json=body).status_code == 403
    assert client.put("/api/projects/show/timeline", json=body, headers=H).status_code == 200


def test_rejects_foreign_host(client):
    assert client.get("/api/projects", headers={"host": "evil.example"}).status_code == 403


def test_path_traversal_blocked(client):
    assert client.get("/api/projects/..").status_code == 404
    assert client.get("/api/projects/%2E%2E%2Fetc").status_code == 404


def test_save_relabels_and_keeps_titles(client):
    body = {"segments": [
        {"kind": "mc", "start": 0, "end": 4},
        {"kind": "song", "start": 4, "end": 12, "title": "Hello"},
    ]}
    data = client.put("/api/projects/show/timeline", json=body, headers=H).json()
    assert [(s["label"], s["title"]) for s in data["segments"]] == [("mc_01", None), ("song_01", "Hello")]


@pytest.mark.parametrize("segments", [
    [{"kind": "song", "start": 0, "end": 6}, {"kind": "mc", "start": 5, "end": 12}],  # 重疊
    [{"kind": "song", "start": 5, "end": 5}],  # 長度 0
    [{"kind": "dance", "start": 0, "end": 5}],  # 不存在的類型
    [{"kind": "song", "start": 0, "end": 60}],  # 超過影片長度
    [],
])
def test_save_validation(client, segments):
    r = client.put("/api/projects/show/timeline", json={"segments": segments}, headers=H)
    assert r.status_code == 422


def test_video_supports_range(client):
    r = client.get("/api/projects/show/video", headers={"range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100


def test_render_job(client, tmp_path):
    r = client.post("/api/projects/show/render", json={"indices": [0, 2], "pad": 0, "copy_streams": True}, headers=H)
    assert r.status_code == 202
    job_id = r.json()["id"]
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            break
        time.sleep(0.1)
    assert job["status"] == "done", job
    assert [p.split("/")[-1] for p in job["result"]["outputs"]] == ["01_song_01.mp4", "02_song_02.mp4"]
    assert client.get("/api/projects/show").json()["outputs"] == [True, False, True]


def test_render_rejects_bad_index(client):
    r = client.post("/api/projects/show/render", json={"indices": [9]}, headers=H)
    assert r.status_code == 422


def test_analyze_missing_file(client):
    r = client.post("/api/analyze", json={"path": "/nope/missing.mp4", "artist": "DAY6"}, headers=H)
    assert r.status_code == 404


def test_analyze_requires_artist_unless_offline(client):
    r = client.post("/api/analyze", json={"path": "/nope/missing.mp4"}, headers=H)
    assert r.status_code == 422 and "歌手" in r.text
    r = client.post("/api/analyze", json={"path": "/nope/missing.mp4", "artist": "  "}, headers=H)
    assert r.status_code == 422
    r = client.post("/api/analyze", json={"path": "/nope/missing.mp4", "online": False}, headers=H)
    assert r.status_code == 404  # 不連網：不用歌手，過了驗證才發現檔案不存在


def test_identify_requires_artist_unless_saved_or_offline(client, tmp_path):
    r = client.post("/api/projects/show/identify", json={"online": True}, headers=H)
    assert r.status_code == 422
    (tmp_path / "out" / "show" / "project.json").write_text('{"artist": "DAY6"}')
    assert client.get("/api/projects/show").json()["artist"] == "DAY6"


def test_identify_with_setlist_offline(client):
    r = client.post("/api/projects/show/identify", json={"setlist": "1. Alpha\n2. Beta", "online": False}, headers=H)
    assert r.status_code == 202
    job_id = r.json()["id"]
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done", job
    data = client.get("/api/projects/show").json()
    songs = [s for s in data["segments"] if s["kind"] == "song"]
    assert [(s["title"], s["title_source"]) for s in songs] == [("Alpha", "setlist"), ("Beta", "setlist")]
    assert "Alpha" in data["setlist"]


def test_save_keeps_artist_and_source(client):
    body = {"segments": [
        {"kind": "song", "start": 0, "end": 5, "title": "X", "artist": "Y", "title_source": "manual"},
        {"kind": "mc", "start": 5, "end": 12, "title": None, "artist": "ignored"},
    ]}
    segs = client.put("/api/projects/show/timeline", json=body, headers=H).json()["segments"]
    assert (segs[0]["artist"], segs[0]["title_source"]) == ("Y", "manual")
    assert segs[1]["artist"] is None


def test_job_cancel():
    import threading

    from concert_cut.web.jobs import JobManager

    jobs = JobManager()
    started = threading.Event()

    def work(job):
        for i in range(1000):
            started.set()
            job.progress(i, 1000)
            time.sleep(0.01)
        return "finished"

    job = jobs.start("identify", work)
    started.wait(1)
    jobs.cancel(job.id)
    for _ in range(100):
        if job.status != "running":
            break
        time.sleep(0.02)
    assert job.status == "cancelled" and job.result is None
    assert jobs.start("analyze", lambda j: "ok")  # 取消後可以開始新工作


def test_cancel_endpoint(client):
    assert client.post("/api/jobs/nope/cancel", headers=H).status_code == 404
