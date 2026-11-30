"""背景工作（分析、輸出）。同一時間只跑一個，避免 8GB 記憶體被吃光。"""

from __future__ import annotations

import threading
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["running", "done", "error", "cancelled"]


class JobCancelled(Exception):
    """使用者按了取消：在下一個檢查點中止工作。"""


@dataclass
class Job:
    id: str
    kind: str
    project: str | None = None
    status: Status = "running"
    done: int = 0
    total: int = 0
    label: str = ""
    log: list[str] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def cancel_requested(self) -> bool:
        return self.cancel_event.is_set()

    def check(self) -> None:
        if self.cancel_event.is_set():
            raise JobCancelled()

    def progress(self, done: int, total: int, label: str = "") -> None:
        """給工作回報進度用；同時是取消的檢查點。"""
        self.done, self.total, self.label = done, total, label
        self.check()

    def add_log(self, message: str) -> None:
        self.log.append(message)
        self.check()

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "project": self.project,
            "status": self.status,
            "progress": {"done": self.done, "total": self.total, "label": self.label},
            "log": list(self.log[-50:]),
            "result": self.result,
            "error": self.error,
            "cancel_requested": self.cancel_requested,
        }


class Busy(RuntimeError):
    pass


class JobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._running: Job | None = None

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    @property
    def running(self) -> Job | None:
        return self._running

    def start(self, kind: str, fn: Callable[[Job], Any], project: str | None = None) -> Job:
        with self._lock:
            if self._running is not None and self._running.status == "running":
                raise Busy(f"已經有工作在跑：{self._running.kind}")
            job = Job(id=uuid.uuid4().hex[:12], kind=kind, project=project)
            self._jobs[job.id] = job
            self._running = job

        def run() -> None:
            try:
                job.result = fn(job)
                job.status = "done"
            except JobCancelled:
                job.log.append("已取消")
                job.status = "cancelled"
            except Exception as exc:  # 任何錯誤都要回報到網頁上
                job.error = str(exc) or exc.__class__.__name__
                job.log.append(traceback.format_exc(limit=3))
                job.status = "error"

        threading.Thread(target=run, daemon=True).start()
        return job

    def cancel(self, job_id: str) -> Job | None:
        job = self._jobs.get(job_id)
        if job is not None and job.status == "running":
            job.cancel_event.set()
        return job
