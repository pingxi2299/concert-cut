"""本機網頁介面的後端。只聽 127.0.0.1。"""


import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, model_validator

from .. import media, pipeline
from ..render import output_path
from ..segment import SegmentParams
from ..timeline import Segment, Timeline
from .jobs import Busy, Job, JobManager

STATIC_DIR = Path(__file__).parent / "static"
WRITE_HEADER = "x-concert-cut"
ARTIST_REQUIRED = "請填歌手／團體（勾選不連網時可以不填）"


# ---------- 資料模型 ----------


class SegmentIn(BaseModel):
    kind: Literal["song", "mc", "other"]
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str | None = Field(default=None, max_length=200)
    artist: str | None = Field(default=None, max_length=200)
    cover_of: str | None = Field(default=None, max_length=200)
    title_source: Literal["shazam", "lyrics", "setlist", "manual"] | None = None

    @model_validator(mode="after")
    def _order(self) -> "SegmentIn":
        if self.end <= self.start:
            raise ValueError("結束時間必須晚於開始時間")
        return self


class TimelineIn(BaseModel):
    segments: list[SegmentIn] = Field(min_length=1)

    @model_validator(mode="after")
    def _no_overlap(self) -> "TimelineIn":
        for a, b in zip(self.segments, self.segments[1:]):
            if b.start < a.end - 1e-3:
                raise ValueError("段落不能重疊，而且要依時間排序")
        return self


class AnalyzeIn(BaseModel):
    path: str = Field(min_length=1)
    reclassify: bool = False
    music_threshold: float = Field(default=SegmentParams.music_threshold, ge=0, le=1)
    speech_threshold: float = Field(default=SegmentParams.speech_threshold, ge=0, le=1)
    min_song: float = Field(default=SegmentParams.min_song, ge=0)
    max_song: float = Field(default=SegmentParams.max_song, ge=0)
    max_mc_gap: float = Field(default=SegmentParams.max_mc_gap, ge=0)
    setlist: str | None = Field(default=None, max_length=20000)
    online: bool = True
    artist: str | None = Field(default=None, max_length=200)
    setlist_ordered: bool | None = None

    @model_validator(mode="after")
    def _artist_required(self) -> "AnalyzeIn":
        if self.online and not (self.artist or "").strip():
            raise ValueError(ARTIST_REQUIRED)
        return self


class RenderIn(BaseModel):
    indices: list[int] = Field(min_length=1)
    pad: float = Field(default=2.0, ge=0, le=30)
    copy_streams: bool = False
    burn: bool = False


class SubtitlesIn(BaseModel):
    translator: Literal["auto", "claude", "deepl", "none"] = "auto"
    labels: list[str] | None = None
    redo: bool = False
    whisper_fallback: bool = False


class IdentifyIn(BaseModel):
    setlist: str | None = Field(default=None, max_length=20000)
    online: bool = True
    overwrite: bool = False
    artist: str | None = Field(default=None, max_length=200)
    setlist_ordered: bool | None = None


class ProjectSummary(BaseModel):
    name: str
    source: str
    source_exists: bool
    duration: float
    songs: int
    segments: int
    updated: float


class RevealIn(BaseModel):
    index: int | None = None


# ---------- App ----------


def create_app(output_root: Path) -> FastAPI:
    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    jobs = JobManager()
    app = FastAPI(title="concert-cut", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # 擋 DNS rebinding：Host 必須是本機
        host = (request.headers.get("host") or "").rsplit(":", 1)[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "只接受本機連線"}, status_code=403)
        # 擋其他網站偷發請求：寫入類請求必須帶自訂標頭（跨站送不出來）
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get(WRITE_HEADER) != "1":
            return JSONResponse({"detail": "缺少必要標頭"}, status_code=403)
        return await call_next(request)

    def project_path(name: str) -> Path:
        path = (output_root / name).resolve()
        if path.parent != output_root or not (path / "timeline.json").is_file():
            raise HTTPException(404, f"找不到專案：{name}")
        return path

    ProjectDir = Annotated[Path, Depends(project_path)]

    api = APIRouter(prefix="/api")

    @api.get("/projects")
    def list_projects() -> list[ProjectSummary]:
        out = []
        for tl_path in output_root.glob("*/timeline.json"):
            try:
                tl = Timeline.load(tl_path)
            except Exception:
                continue
            out.append(
                ProjectSummary(
                    name=tl_path.parent.name,
                    source=tl.source,
                    source_exists=Path(tl.source).is_file(),
                    duration=tl.duration,
                    songs=len(tl.songs()),
                    segments=len(tl.segments),
                    updated=tl_path.stat().st_mtime,
                )
            )
        return sorted(out, key=lambda p: p.updated, reverse=True)

    @api.get("/projects/{name}")
    def get_project(project: ProjectDir) -> dict:
        tl = Timeline.load(project / "timeline.json")
        data = tl.to_dict()
        data["name"] = project.name
        data["source_exists"] = Path(tl.source).is_file()
        data["outputs"] = [
            output_path(project, tl, i).exists() for i in range(len(tl.segments))
        ]
        setlist = project / "setlist.txt"
        data["setlist"] = setlist.read_text(encoding="utf-8") if setlist.exists() else ""
        meta = pipeline.load_meta(project)
        data["artist"] = meta.get("artist", "")
        data["setlist_ordered"] = meta.get("setlist_ordered", True)
        return data

    @api.put("/projects/{name}/timeline")
    def save_timeline(project: ProjectDir, body: TimelineIn) -> dict:
        path = project / "timeline.json"
        old = Timeline.load(path)
        last_end = body.segments[-1].end
        if last_end > old.duration + 1:
            raise HTTPException(422, "段落超過影片長度")
        tl = Timeline(
            source=old.source,
            duration=old.duration,
            segments=[
                Segment(
                    s.kind, s.start, s.end,
                    title=(s.title or None),
                    artist=(s.artist or None) if s.title else None,
                    cover_of=(s.cover_of or None) if s.title else None,
                    title_source=s.title_source if s.title else None,
                )
                for s in body.segments
            ],
        )
        tl.assign_labels()
        tl.save(path)
        return get_project(project)

    @api.get("/projects/{name}/scores")
    def get_scores(project: ProjectDir) -> dict:
        frames = project / "frames.npz"
        if not frames.exists():
            return {"hop": 1.0, "music": [], "speech": [], "crowd": []}
        d = np.load(frames)
        return {
            "hop": float(d["hop"]),
            **{k: np.round(d[k], 2).tolist() for k in ("music", "speech", "crowd")},
        }

    @api.get("/projects/{name}/video")
    def get_video(project: ProjectDir) -> FileResponse:
        src = Path(Timeline.load(project / "timeline.json").source)
        if not src.is_file():
            raise HTTPException(404, "原始影片不見了（被移動或刪除？）")
        return FileResponse(src)

    @api.post("/pick")
    def pick_file() -> dict:
        """在 Mac 上跳出系統的「選擇檔案」視窗。"""
        if sys.platform != "darwin":
            raise HTTPException(501, "只有 macOS 支援選擇視窗，請直接貼上影片路徑")
        script = (
            'tell application "System Events" to activate\n'
            'POSIX path of (choose file with prompt "選擇演唱會錄影" of type {"public.movie"})'
        )
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if out.returncode != 0:  # 使用者按取消
            return {"path": None}
        return {"path": out.stdout.strip()}

    @api.post("/analyze", status_code=202)
    def start_analyze(body: AnalyzeIn) -> dict:
        video = Path(body.path).expanduser()
        if not video.is_file():
            raise HTTPException(404, f"找不到影片：{video}")
        params = SegmentParams(
            music_threshold=body.music_threshold,
            speech_threshold=body.speech_threshold,
            min_song=body.min_song,
            max_song=body.max_song,
            max_mc_gap=body.max_mc_gap,
        )

        def run(job: Job):
            tl_path = pipeline.analyze(
                video, output_root, params, reclassify=body.reclassify, log=job.add_log, progress=job.progress,
                setlist_text=body.setlist, online=body.online, artist=body.artist,
                setlist_ordered=body.setlist_ordered,
            )
            return {"project": tl_path.parent.name}

        return _start(jobs, "analyze", run, project=video.stem)

    @api.post("/projects/{name}/render", status_code=202)
    def start_render(project: ProjectDir, body: RenderIn) -> dict:
        tl = Timeline.load(project / "timeline.json")
        if any(not 0 <= i < len(tl.segments) for i in body.indices):
            raise HTTPException(422, "段落編號超出範圍")
        if not Path(tl.source).is_file():
            raise HTTPException(404, "原始影片不見了")

        def run(job: Job):
            outputs = pipeline.render(
                project / "timeline.json", body.indices, pad=body.pad, copy=body.copy_streams,
                progress=job.progress, burn=body.burn,
            )
            return {"outputs": [str(p) for p in outputs]}

        return _start(jobs, "render", run, project=project.name)

    @api.post("/projects/{name}/identify", status_code=202)
    def start_identify(project: ProjectDir, body: IdentifyIn) -> dict:
        if not Path(Timeline.load(project / "timeline.json").source).is_file():
            raise HTTPException(404, "原始影片不見了")
        saved = pipeline.load_meta(project).get("artist", "")
        if body.online and not ((body.artist or "").strip() or saved):
            raise HTTPException(422, ARTIST_REQUIRED)

        def run(job: Job):
            return pipeline.identify(
                project / "timeline.json", setlist_text=body.setlist, online=body.online,
                overwrite=body.overwrite, log=job.add_log, progress=job.progress, artist=body.artist,
                setlist_ordered=body.setlist_ordered,
            )

        return _start(jobs, "identify", run, project=project.name)

    @api.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        job = jobs.cancel(job_id)
        if job is None:
            raise HTTPException(404, "找不到這個工作")
        return job.snapshot()

    @api.post("/projects/{name}/subtitles", status_code=202)
    def start_subtitles(project: ProjectDir, body: SubtitlesIn) -> dict:
        if not Path(Timeline.load(project / "timeline.json").source).is_file():
            raise HTTPException(404, "原始影片不見了")

        def run(job: Job):
            return pipeline.make_subtitles(
                project / "timeline.json", labels=body.labels, translator=body.translator,
                whisper_fallback=body.whisper_fallback, redo=body.redo,
                log=job.add_log, progress=job.progress,
            )

        return _start(jobs, "subtitles", run, project=project.name)

    @api.get("/projects/{name}/subtitles")
    def get_subtitles(project: ProjectDir) -> dict:
        from ..subtitles import SubtitleStore

        return {"songs": [s.to_dict() for s in SubtitleStore(project).songs]}

    @api.get("/jobs/current")
    def current_job() -> dict | None:
        job = jobs.running
        return job.snapshot() if job else None

    @api.get("/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "找不到這個工作")
        return job.snapshot()

    @api.post("/projects/{name}/reveal")
    def reveal(project: ProjectDir, body: Annotated[RevealIn, Body()]) -> dict:
        target = project
        if body.index is not None:
            tl = Timeline.load(project / "timeline.json")
            if 0 <= body.index < len(tl.segments) and output_path(project, tl, body.index).exists():
                target = output_path(project, tl, body.index)
        if sys.platform == "darwin":
            subprocess.run(["open", "-R", str(target)], check=False)
        return {"path": str(target)}

    app.include_router(api)
    app.frontend("/", directory=STATIC_DIR)
    return app


def _start(jobs: JobManager, kind: str, fn, project: str | None) -> dict:
    try:
        return jobs.start(kind, fn, project=project).snapshot()
    except Busy as exc:
        raise HTTPException(409, str(exc)) from exc


def serve(output_root: Path, port: int = 8765, open_browser: bool = True) -> None:
    import uvicorn

    media.require_ffmpeg()
    url = f"http://127.0.0.1:{port}/"
    print(f"🎛️  concert-cut 介面：{url}  （按 Ctrl+C 結束）")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(output_root), host="127.0.0.1", port=port, log_level="warning")
