"""REST API + SSE query stream (contract: docs/IMPLEMENTATION.md)."""
from __future__ import annotations

import json
import queue
import threading
from pathlib import Path

import pyoxigraph as ox
from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from .. import suggestions as SG
from .. import tracing
from ..history import learn_result
from ..agent.hybrid import run_hybrid
from ..agent.query import run_query
from ..graph import facts as F
from ..graph import purge as P
from ..graph import review
from ..graph import vocab as V
from ..graph.store import term_to_json
from ..graph.views import ALL_LAYERS, ViewBuilder, full_graph, graph_diff, node_detail
from ..ingest import sync as S
from ..state import AppContext

router = APIRouter(prefix="/api")


def ctx_of(request: Request) -> AppContext:
    return request.app.state.ctx


# ---- health & settings ---------------------------------------------------------------
@router.get("/health")
def health(request: Request):
    ctx = ctx_of(request)
    problems = ctx.settings.problems()
    return {"ok": not problems, "offline": ctx.settings.offline, "model": ctx.llm.model,
            "llm_provider": ctx.settings.llm_provider, "embedding_provider": ctx.settings.embedding_provider,
            "configured": not problems, "problems": problems, "tracing": tracing.enabled(),
            # the knowledge folder for the UI (absolute, resolved); never secrets
            "kb_dir": str(Path(ctx.settings.kb_dir).resolve()), "file_count": len(SG.live_files(ctx)),
            "last_sync_at": SG.last_sync_at(ctx)}


@router.get("/suggestions")
def suggestions(request: Request, refresh: bool = False):
    """Starter questions grounded in the indexed files (cached; one light LLM call per changed file set)."""
    ctx = ctx_of(request)
    out = SG.get(ctx, refresh=refresh)
    return {**out, "kb_dir": str(Path(ctx.settings.kb_dir).resolve())}


@router.get("/settings")
def get_settings(request: Request):
    return {**ctx_of(request).settings.public(), "tracing": tracing.enabled()}


@router.patch("/settings")
def patch_settings(request: Request, patch: dict = Body(...)):
    ctx = ctx_of(request)
    try:
        ctx.settings.apply({k: v for k, v in patch.items() if k in ctx.settings.tunables()})
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {**ctx.settings.public(), "tracing": tracing.enabled()}


# ---- sync -------------------------------------------------------------------------------
@router.post("/sync/preview")
def sync_preview(request: Request):
    return S.preview(ctx_of(request))


@router.post("/sync/run")
def sync_run(request: Request, body: dict = Body(default={})):
    ctx = ctx_of(request)
    new_versions = (body or {}).get("new_versions") or {}

    def job_fn(progress):
        out = S.run_sync(ctx, new_versions, progress)
        SG.record_sync(ctx)
        if out["new"] or out["changed"] or out["deleted"] or not SG.cache_path(ctx).exists():
            progress(1.0, "Suggesting starter questions")
            SG.refresh_after_sync(ctx)  # one light LLM call, only when the file set changed
        progress(1.0, "Sync finished")
        return out

    job = ctx.jobs.start(job_fn)
    return {"job_id": job.id}


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    job = ctx_of(request).jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return job.to_api()


# ---- query (SSE) -------------------------------------------------------------------------
@router.post("/query")
def query(request: Request, body: dict = Body(...)):
    ctx = ctx_of(request)
    question = str((body or {}).get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question is required")
    events: queue.Queue = queue.Queue()
    # The question's saved view (for the UI's history): written here, never read by the agent.
    qid = ctx.history.create(question)

    def worker():  # the agent runs in one thread (it holds the store lock while inserting)
        runner = run_query if ctx.settings.query_mode == "graph_first" else run_hybrid
        try:
            for ev in runner(ctx, question):
                if ev.get("type") == "answer":
                    ev = {**ev, "question_id": qid}
                _save_event(ctx, qid, ev)
                events.put(ev)
        finally:
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            ev = events.get()
            if ev is None:
                break
            yield f"data: {json.dumps(ev, default=str, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _save_event(ctx: AppContext, qid: str, ev: dict) -> None:
    try:
        ctx.history.record_event(qid, ev)
        if ev.get("type") == "answer" and ev.get("learn_job"):
            ctx.jobs.watch(ev["learn_job"], lambda job: ctx.history.set_learn(qid, learn_result(job)))
    except Exception:  # the saved view is a UI convenience; it never breaks a question
        pass


# ---- saved question views (chat history) ----------------------------------------------------
@router.get("/questions")
def questions(request: Request, limit: int = Query(50, ge=1, le=500), full: bool = False):
    """Recent questions, oldest first. `full=true` returns whole records (as GET /api/questions/{id})."""
    return ctx_of(request).history.list(limit, full)


@router.get("/questions/{qid}")
def question(request: Request, qid: str):
    rec = ctx_of(request).history.get(qid)
    if rec is None:
        raise HTTPException(404, "unknown question")
    return rec


@router.delete("/questions")
def clear_questions(request: Request):
    """Forget the saved chat history (the graph and the facts learned from questions are kept)."""
    return {"deleted": ctx_of(request).history.clear()}


# ---- graph views ---------------------------------------------------------------------------
@router.get("/graph")
def graph(request: Request, include_stale: bool = False, include_questions: bool = False, layers: str | None = None):
    chosen = tuple(x.strip() for x in layers.split(",") if x.strip()) if layers else ALL_LAYERS
    unknown = [x for x in chosen if x not in ALL_LAYERS]
    if unknown:
        raise HTTPException(400, f"unknown layers: {unknown}")
    return full_graph(ctx_of(request).store, include_stale, include_questions, chosen)


@router.get("/node")
def node(request: Request, iri: str = Query(...)):
    d = node_detail(ctx_of(request).store, iri)
    if d is None:
        raise HTTPException(404, "unknown node")
    return d


@router.get("/edge/evidence")
def edge_evidence(request: Request, s: str, p: str, o: str):
    store = ctx_of(request).store
    receipts = []
    for f in F.facts_about(store, s, statuses_ok=tuple(V.ALL_STATUSES)):
        if f.p != p:
            continue
        target = f.o.value if isinstance(f.o, ox.NamedNode) else ViewBuilder(store).literal_node(f, "enrichment")["id"]
        if o in (target, f.o.value) or F.norm_literal(o) == F.norm_literal(f.o.value):
            for r in F.receipts_of(store, f.iri):
                d = r.to_api()
                d["conflicts_with"] = F.conflicts_of(store, f.iri)
                receipts.append(d)
    return {"receipts": receipts}


# ---- enrichments & review --------------------------------------------------------------------
@router.get("/enrichments")
def enrichments(request: Request):
    return F.runs(ctx_of(request).store)


@router.get("/review-queue")
def review_queue(request: Request):
    return [r for r in F.runs(ctx_of(request).store) if r["review_status"] == "pending"]


def _run_or_404(store, graph_id: str) -> str:
    run = V.run_from_graph_id(graph_id)
    if not store.quads(s=V.g_enrich(run), g=V.G_META):
        raise HTTPException(404, f"unknown enrichment graph {graph_id}")
    return run


@router.post("/enrichments/{graph_id:path}/accept")
def accept(request: Request, graph_id: str):
    store = ctx_of(request).store
    review.accept(store, _run_or_404(store, graph_id))
    return {"ok": True}


@router.post("/enrichments/{graph_id:path}/reject")
def reject(request: Request, graph_id: str):
    store = ctx_of(request).store
    review.reject(store, _run_or_404(store, graph_id))
    return {"ok": True}


@router.get("/enrichments/{graph_id:path}")
def enrichment(request: Request, graph_id: str):
    store = ctx_of(request).store
    run = _run_or_404(store, graph_id)
    return {"graph_id": V.graph_id_of_run(run), **graph_diff(store, run)}


# ---- files ---------------------------------------------------------------------------------------
@router.get("/files")
def files(request: Request):
    store = ctx_of(request).store
    out = []
    for path, k in sorted(S.known_files(ctx_of(request)).items()):
        chunks = len(store.quads(s=k["iri"], p=V.kg("hasChunk"), g=V.g_source(k["fid"])))
        nv = store.value(k["iri"], V.kg("newVersionOf"), V.G_META)
        out.append({"path": path, "iri": k["iri"], "status": k["status"], "chunks": chunks, "hash": k["hash"],
                    "new_version_of": nv.value if nv is not None else None})
    return out


@router.post("/files/new-version")
def new_version(request: Request, body: dict = Body(...)):
    try:
        result = S.apply_new_version(ctx_of(request), body["new_path"], body["old_path"])
    except KeyError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, **result}


# ---- raw SPARQL console ----------------------------------------------------------------------------
@router.post("/sparql")
def sparql(request: Request, body: dict = Body(...)):
    from ..graph.store import _UPDATE_RE, _mask_literals

    q = str((body or {}).get("query") or "")
    if _UPDATE_RE.search(_mask_literals(q)):
        raise HTTPException(400, "read-only console: updates are not allowed")
    try:
        res = ctx_of(request).store.run_query(q, union=True)
    except (SyntaxError, ValueError, OSError, RuntimeError) as e:
        raise HTTPException(400, f"SPARQL error: {e}")
    if res[0] == "boolean":
        return {"boolean": res[1]}
    if res[0] == "select":
        _, variables, rows = res
        return {"vars": variables, "rows": [{k: term_to_json(v) for k, v in r.items() if v is not None} for r in rows]}
    triples = res[1]
    return {"vars": ["s", "p", "o"], "rows": [{"s": term_to_json(t.subject), "p": term_to_json(t.predicate),
                                               "o": term_to_json(t.object)} for t in triples]}


# ---- schema map -------------------------------------------------------------------------------------
@router.get("/schema-map")
def schema_map(request: Request):
    """Class-level map of live facts: [{subject_class, property, object_class, count, line}]."""
    from ..graph.schema_map import get_map

    return {"rows": [r.to_api() for r in get_map(ctx_of(request).store)]}


# ---- purge ------------------------------------------------------------------------------------------
@router.post("/purge/preview")
def purge_preview(request: Request, body: dict = Body(default={})):
    try:
        return P.preview(ctx_of(request).store, (body or {}).get("before"))
    except ValueError as e:
        raise HTTPException(400, f"bad 'before' timestamp: {e}")


@router.post("/purge")
def purge(request: Request, body: dict = Body(default={})):
    ctx = ctx_of(request)
    body = body or {}
    try:
        return P.purge(ctx.store, ctx.settings.backup_dir, body.get("before"), bool(body.get("backup", True)), ctx.vectors)
    except ValueError as e:
        raise HTTPException(400, f"bad 'before' timestamp: {e}")
