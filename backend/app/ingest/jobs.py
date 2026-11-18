"""In-process background jobs with progress (GET /api/jobs/{id})."""
from __future__ import annotations

import threading
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Job:
    id: str
    status: str = "running"  # running | done | failed
    progress: float = 0.0
    message: str = ""
    result: dict | None = None
    log: list[str] = field(default_factory=list)
    callbacks: list[Callable[["Job"], None]] = field(default_factory=list, repr=False)

    def to_api(self) -> dict:
        return {"id": self.id, "status": self.status, "progress": round(self.progress, 3),
                "message": self.message, "result": self.result}


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._cb_lock = threading.Lock()

    def start(self, fn: Callable[[Callable[[float, str], None]], dict], background: bool = True) -> Job:
        job = Job(id=uuid.uuid4().hex[:12])
        self.jobs[job.id] = job

        def progress(fraction: float, message: str) -> None:
            job.progress = max(job.progress, min(1.0, fraction))
            job.message = message
            job.log.append(message)

        def run() -> None:
            try:
                job.result = fn(progress)
                job.progress, job.status = 1.0, "done"
                job.message = job.message or "done"
            except Exception as e:
                job.status = "failed"
                job.message = str(e) or e.__class__.__name__
                job.log.append(traceback.format_exc())
            with self._cb_lock:
                callbacks, job.callbacks = job.callbacks, []
            for cb in callbacks:
                _safe_call(cb, job)

        if background:
            threading.Thread(target=run, daemon=True).start()
        else:
            run()
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def watch(self, job_id: str, callback: Callable[[Job], None]) -> bool:
        """Call `callback(job)` once the job has finished (right away if it already has). False: unknown job."""
        job = self.jobs.get(job_id)
        if job is None:
            return False
        with self._cb_lock:
            if job.status == "running":
                job.callbacks.append(callback)
                return True
        _safe_call(callback, job)
        return True


def _safe_call(cb: Callable[[Job], None], job: Job) -> None:
    try:
        cb(job)
    except Exception:
        job.log.append("callback failed:\n" + traceback.format_exc())
