"""Suggested starter questions for the empty chat screen, grounded in the indexed files.

One light LLM call per change of the live file set (normally right after a Sync), cached in
DATA_DIR/suggestions.json. The cache key is a fingerprint of the live files (path + content hash),
so a Sync that adds, changes or removes files invalidates it and an unchanged Sync keeps it.
Like the saved question views, nothing under app/agent reads this.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .graph import vocab as V
from .llm import tasks as T
from .state import AppContext

log = logging.getLogger("uvicorn.error")
_lock = threading.Lock()

MAX_FILES = 40  # files shown to the model (summaries are short)
MAX_ENTITIES = 25
N_QUESTIONS = 4


def cache_path(ctx: AppContext) -> Path:
    return ctx.settings.data_dir / "suggestions.json"


def live_files(ctx: AppContext) -> list[dict]:
    from .ingest.sync import known_files  # local import: sync imports state

    return [{"path": p, **k} for p, k in sorted(known_files(ctx).items()) if k["status"] == V.LIVE]


def fingerprint(files: list[dict]) -> str:
    h = hashlib.sha1()
    for f in files:
        h.update(f"{f['path']}\0{f['hash']}\n".encode())
    return h.hexdigest()[:20]


def _title(ctx: AppContext, fid: str, path: str) -> str:
    first = ctx.store.value(V.chunk_iri(fid, 0), V.kg("sectionTitle"), V.g_source(fid))
    if first is not None and 2 < len(first.value.strip()) <= 80:
        return first.value.strip()
    stem = PurePosixPath(path).stem
    return re.sub(r"[_\-]+", " ", stem).strip() or path


def _inputs(ctx: AppContext, files: list[dict]) -> tuple[list[dict], list[dict]]:
    store = ctx.store
    out_files = []
    for f in files[:MAX_FILES]:
        g = V.g_ingest(f["fid"])
        summary = store.value(f["iri"], V.kg("summary"), g)
        out_files.append({
            "path": f["path"],
            "title": _title(ctx, f["fid"], f["path"]),
            "summary": (summary.value if summary is not None else "")[:400],
            "keywords": [k.value for k in store.values(f["iri"], V.kg("keyword"), g)][:8],
        })
    statuses = store.statuses()
    live_ingest = {f"<{V.g_ingest(f['fid'])}>" for f in files}
    counts: dict[str, int] = {}
    if live_ingest:
        rows = store.select(
            f"""SELECT ?e (COUNT(?c) AS ?n) WHERE {{
                  VALUES ?g {{ {' '.join(sorted(live_ingest))} }}
                  GRAPH ?g {{ ?c kg:mentions ?e }}
                }} GROUP BY ?e ORDER BY DESC(?n) LIMIT {MAX_ENTITIES * 2}"""
        )
        for r in rows:
            e = r["e"].value
            if statuses.get(e, V.LIVE) == V.LIVE:
                counts[e] = int(r["n"].value)
    entities = []
    for e, n in sorted(counts.items(), key=lambda kv: -kv[1])[:MAX_ENTITIES]:
        label = store.value(e, V.RDFS_LABEL)
        if label is None:
            continue
        t = next((q.object.value for q in store.quads(s=e, p=V.RDF_TYPE) if q.object.value.startswith(V.KG)), "")
        entities.append({"label": label.value, "type": t[len(V.KG):] if t else "", "mentions": n})
    return out_files, entities


def _read_cache(ctx: AppContext) -> dict | None:
    try:
        return json.loads(cache_path(ctx).read_text())
    except (OSError, ValueError):
        return None


def _write_cache(ctx: AppContext, data: dict) -> None:
    try:
        p = cache_path(ctx)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    except OSError as e:  # the suggestions are a convenience; never fail because of them
        log.warning("could not write %s: %s", cache_path(ctx), e)


def _offline_questions(files: list[dict], entities: list[dict]) -> list[str]:
    from .llm.offline import OfflineProvider

    return OfflineProvider()._suggest_questions({"files": files, "entities": entities, "n": N_QUESTIONS})["questions"]


def get(ctx: AppContext, *, refresh: bool = False) -> dict:
    """{questions, fingerprint, generated_at, source: llm|offline|fallback|none, file_count}.

    Returns the cached questions while the live file set is unchanged; otherwise makes ONE LLM call
    and caches the result. No live files -> no questions (and no call)."""
    files = live_files(ctx)
    fp = fingerprint(files)
    if not files:
        return {"questions": [], "fingerprint": fp, "generated_at": None, "source": "none", "file_count": 0}
    with _lock:
        cached = _read_cache(ctx)
        if not refresh and cached and cached.get("fingerprint") == fp:
            return {**cached, "file_count": len(files)}
        f_in, e_in = _inputs(ctx, files)
        source = "offline" if ctx.llm.offline else "llm"
        try:
            questions = T.suggest_questions(ctx.llm, f_in, e_in, N_QUESTIONS)
        except Exception as e:  # not configured / network: deterministic starters instead
            log.warning("suggest_questions failed: %s", e.__class__.__name__)
            questions, source = [], "fallback"
        if not questions:
            questions = _offline_questions(f_in, e_in)
            source = source if source == "offline" else "fallback"
        data = {"questions": questions, "fingerprint": fp, "source": source,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        _write_cache(ctx, data)
        return {**data, "file_count": len(files)}


def refresh_after_sync(ctx: AppContext) -> None:
    """Called at the end of a Sync job: regenerate only if the file set changed (cache otherwise)."""
    try:
        get(ctx)
    except Exception as e:  # never fail a finished Sync because of the starters
        log.warning("suggestions refresh failed: %s", e)


# ---- last sync time (for the empty screen) -----------------------------------------------
def sync_state_path(ctx: AppContext) -> Path:
    return ctx.settings.data_dir / "sync_state.json"


def record_sync(ctx: AppContext) -> None:
    try:
        p = sync_state_path(ctx)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"last_sync_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    except OSError:
        pass


def last_sync_at(ctx: AppContext) -> str | None:
    try:
        return json.loads(sync_state_path(ctx).read_text()).get("last_sync_at")
    except (OSError, ValueError):
        pass
    from .graph import facts as F  # older data dirs: newest sync enrichment run

    syncs = [r["created_at"] for r in F.runs(ctx.store) if r["kind"] == "sync"]
    return max(syncs) if syncs else None
