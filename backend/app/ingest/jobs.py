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

    def to_api(self) -> dict:
        return {"id": self.id, "status": self.status, "progress": round(self.progress, 3),
                "message": self.message, "result": self.result}


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}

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

        if background:
            threading.Thread(target=run, daemon=True).start()
        else:
            run()
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)
