"""Saved question views (chat history) for the UI: GET /api/questions, GET /api/questions/{id}.

One small JSON file per question under DATA_DIR/questions/. Each record keeps what the UI needs to redraw that
question's graph view after a reload: the answer (text, sources, used facts, SPARQL, rows, timings), the steps,
the background learning result (new nodes and edges) and the cited passages.

This store is written by the API layer only and is NEVER read when answering: every question stays independent
(no conversation memory). Nothing under app/agent imports this module.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

_ID_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_INTERRUPTED = "interrupted"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cited_chunks(sources: list[dict]) -> list[dict]:
    """Text passages an answer cited directly (sources without a fact statement), one per chunk."""
    out, seen = [], set()
    for s in sources or []:
        if s.get("statement") or not s.get("chunk") or s["chunk"] in seen:
            continue
        seen.add(s["chunk"])
        out.append({"chunk": s["chunk"], "file": s.get("file"), "path": s.get("path")})
    return out


def learn_result(job) -> dict:
    """The learning job's outcome as stored on the question."""
    if job is None:
        return {"state": _INTERRUPTED, "note": "the learning job is no longer known (backend restarted?)"}
    if job.status == "running":
        return {"state": "running", "job_id": job.id}
    if job.status != "done":
        return {"state": "failed", "job_id": job.id, "note": job.message}
    r = job.result or {}
    return {"state": "done", "job_id": job.id, "graph_id": r.get("graph_id"), "nodes": r.get("nodes") or [],
            "edges": r.get("edges") or [], "created": r.get("created", 0), "reused": r.get("reused", 0),
            "changes": r.get("changes") or [], "note": r.get("note"), "pending": bool(r.get("pending"))}


class QuestionHistory:
    """Thread-safe record store; `path=None` keeps it in memory (tests)."""

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        if self.path and self.path.is_dir():
            for f in self.path.glob("*.json"):
                try:
                    rec = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                if not isinstance(rec, dict) or not rec.get("id"):
                    continue
                # jobs and streams live in memory: anything still running when the backend stopped is lost
                if rec.get("status") == "running":
                    rec["status"] = _INTERRUPTED
                if (rec.get("learn") or {}).get("state") == "running":
                    rec["learn"] = {**rec["learn"], "state": _INTERRUPTED,
                                    "note": "the backend restarted before learning finished"}
                self._items[rec["id"]] = rec

    # ---- writes ---------------------------------------------------------------------------------
    def create(self, question: str) -> str:
        # microseconds keep questions asked within the same second in the order they were asked
        qid = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f") + "-" + uuid.uuid4().hex[:8]
        rec = {"id": qid, "question": question, "asked_at": _now(), "status": "running", "steps": [],
               "sparql": [], "triples": None, "answer": None, "learn": None, "cited_chunks": [], "error": None}
        with self._lock:
            self._items[qid] = rec
            self._save(rec)
        return qid

    def record_event(self, qid: str, ev: dict) -> None:
        """Fold one query stream event into the question's record."""
        t = ev.get("type")
        with self._lock:
            rec = self._items.get(qid)
            if rec is None:
                return
            if t == "step":
                rec["steps"].append({"stage": ev.get("stage"), "message": ev.get("message")})
                return  # steps are saved with the next answer/done; saves stay cheap while streaming
            if t == "sparql":
                rec["sparql"].append(ev.get("query"))
                return
            if t == "triples":
                rec["triples"] = {"graph_id": ev.get("graph_id"), "nodes": ev.get("nodes") or [],
                                  "edges": ev.get("edges") or []}
            elif t == "error":
                rec["error"] = ev.get("message")
            elif t == "answer":
                rec["answer"] = {k: v for k, v in ev.items() if k != "type"}
                rec["status"] = ev.get("status") or "failed"
                rec["cited_chunks"] = cited_chunks(ev.get("sources") or [])
                if ev.get("learn_job"):
                    rec["learn"] = {"state": "running", "job_id": ev["learn_job"]}
            elif t == "done":
                if rec["status"] == "running":
                    rec["status"] = "failed"
            self._save(rec)

    def set_learn(self, qid: str, learn: dict) -> None:
        with self._lock:
            rec = self._items.get(qid)
            if rec is None:
                return
            rec["learn"] = learn
            self._save(rec)

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items.clear()
            # every saved question (answer + its graph view), including files that failed to load
            if self.path and self.path.exists():
                for f in self.path.glob("*.json"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
            return n

    # ---- reads (API only) ---------------------------------------------------------------------------
    def get(self, qid: str) -> dict | None:
        if not _ID_RE.match(qid or ""):
            return None
        with self._lock:
            rec = self._items.get(qid)
            return json.loads(json.dumps(rec, default=str)) if rec else None

    def list(self, limit: int = 50, full: bool = False) -> list[dict]:
        """The most recent `limit` questions, oldest first (chat order)."""
        with self._lock:
            recs = sorted(self._items.values(), key=lambda r: (r.get("asked_at") or "", r["id"]))[-max(0, limit):]
            recs = json.loads(json.dumps(recs, default=str))
        return recs if full else [summary(r) for r in recs]

    # ---- internals -------------------------------------------------------------------------------
    def _save(self, rec: dict) -> None:
        if not self.path:
            return
        try:
            self.path.mkdir(parents=True, exist_ok=True)
            tmp = self.path / f".{rec['id']}.tmp"
            tmp.write_text(json.dumps(rec, default=str, ensure_ascii=False))
            os.replace(tmp, self.path / f"{rec['id']}.json")
        except OSError:
            pass  # the history is a convenience for the UI; answering never depends on it


def summary(rec: dict) -> dict:
    a = rec.get("answer") or {}
    learn = rec.get("learn") or {}
    return {"id": rec["id"], "question": rec.get("question"), "asked_at": rec.get("asked_at"),
            "status": rec.get("status"), "used_facts": len(a.get("used_facts") or []),
            "sources": len(a.get("sources") or []), "cited_chunks": len(rec.get("cited_chunks") or []),
            "learn_state": learn.get("state"), "new_facts": learn.get("created", 0) if learn else 0,
            "new_edges": len(learn.get("edges") or []) + len((rec.get("triples") or {}).get("edges") or [])}
