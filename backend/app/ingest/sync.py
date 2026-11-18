"""Sync: free scan + preview, then a run on the difference only."""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable

import numpy as np

from .. import tracing
from ..embeddings.offline import HashedEmbeddings
from ..graph import facts as F
from ..graph import vocab as V
from ..graph.store import iri
from ..llm import heuristics as H
from ..parsers.registry import parse
from ..state import AppContext
from . import recheck as R
from .chunking import chunk_doc
from .pipeline import estimate_ingest_calls, ingest_file
from .similarity import link_files, retract_links_for_file
from .source import Item, LocalFolderSource, sha256

PREDECESSOR_SUMMARY_SIM = 0.9
PREDECESSOR_NAME_SIM = 0.6

Progress = Callable[[float, str], None]


@dataclass
class ScanResult:
    new: list[Item] = field(default_factory=list)
    changed: list[Item] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)  # paths
    unchanged: int = 0
    hashes: dict[str, str] = field(default_factory=dict)
    data: dict[str, bytes] = field(default_factory=dict)


def known_files(ctx: AppContext) -> dict[str, dict]:
    """path -> {iri, fid, hash, status} for every file the graph has seen."""
    statuses = ctx.store.statuses()
    rows = ctx.store.select(
        """SELECT ?f ?path ?hash WHERE { GRAPH ?g { ?f a kg:Document ; kg:path ?path ; kg:contentHash ?hash } }"""
    )
    out = {}
    for r in rows:
        f = r["f"].value
        out[r["path"].value] = {
            "iri": f,
            "fid": f[len(V.RES + "file/"):],
            "hash": r["hash"].value,
            "status": statuses.get(f, V.LIVE),
        }
    return out


def scan(ctx: AppContext) -> ScanResult:
    source = LocalFolderSource(ctx.settings.kb_dir)
    known = known_files(ctx)
    res = ScanResult()
    seen = set()
    for item in source.list_items():
        data = source.fetch(item)
        h = sha256(data)
        res.hashes[item.path], res.data[item.path] = h, data
        seen.add(item.path)
        k = known.get(item.path)
        if k is None or k["status"] != V.LIVE:
            res.new.append(item)
        elif k["hash"] != h:
            res.changed.append(item)
        else:
            res.unchanged += 1
    res.deleted = sorted(p for p, k in known.items() if k["status"] == V.LIVE and p not in seen)
    return res


# ---- preview --------------------------------------------------------------------
def preview(ctx: AppContext) -> dict:
    res = scan(ctx)
    known = known_files(ctx)
    entities = F.live_entities(ctx.store)
    entities_with_facts = {f.s for f in F.all_facts(ctx.store, (V.LIVE,))}
    est = 0
    new_out = []
    for item in res.new:
        data = res.data[item.path]
        doc = parse(item.path, data)
        chunks = chunk_doc(doc)
        est += _estimate_file(ctx, doc, chunks, entities, entities_with_facts, old_file=None)
        new_out.append({"path": item.path, "suggested_predecessors": suggest_predecessors(ctx, item.path, doc.text, known, res)})
    for item in res.changed:
        doc = parse(item.path, res.data[item.path])
        chunks = chunk_doc(doc)
        est += _estimate_file(ctx, doc, chunks, entities, entities_with_facts, old_file=known[item.path]["iri"])
    if res.new or res.changed or res.deleted:
        est += 1  # starter questions for the empty chat screen (app/suggestions.py)
    if not ctx.llm.counts_toward_cost:
        est = 0
    return {
        "new": new_out,
        "changed": [i.path for i in res.changed],
        "deleted": res.deleted,
        "unchanged": res.unchanged,
        "estimated_llm_calls": est,
    }


def _estimate_file(ctx, doc, chunks, entities, entities_with_facts, old_file) -> int:
    calls = estimate_ingest_calls(doc, chunks)
    if any(c.kind == "sheet" for c in chunks):
        calls += 1  # spreadsheet rows loaded into the graph
    if chunks and entities:
        calls += 1  # entity resolution
    low = doc.text.lower()
    recheck_entities = {
        e["iri"] for e in entities
        if e["iri"] in entities_with_facts and any(n.lower() in low for n in [e["label"], *e["aliases"]])
    }
    if old_file:
        for r in F.receipts_from_file(ctx.store, old_file):
            fact = F.get_fact(ctx.store, r.fact)
            if fact:
                recheck_entities.add(fact.s)
    return calls + len(recheck_entities)


_fingerprint = HashedEmbeddings(dim=1024)


def suggest_predecessors(ctx: AppContext, path: str, text: str, known: dict, res: ScanResult) -> list[str]:
    """Likely predecessors of a new file: similar name, or summary similarity >= 0.9 (free, local)."""
    candidates = [p for p, k in known.items() if p != path and (k["status"] == V.LIVE)]
    stem = PurePosixPath(path).stem.lower()
    new_summary = H.first_sentences(text, n=3) if text else ""
    scored = []
    for p in candidates:
        fid = known[p]["fid"]
        name_sim = difflib.SequenceMatcher(None, stem, PurePosixPath(p).stem.lower()).ratio()
        if PurePosixPath(p).suffix != PurePosixPath(path).suffix:
            name_sim *= 0.8
        summary_sim = 0.0
        old_summary = ctx.store.value(V.file_iri(fid), V.kg("summary"), V.g_ingest(fid))
        old_text_summary = _old_first_sentences(ctx, fid)
        if new_summary and (old_summary is not None or old_text_summary):
            vecs = _fingerprint.embed([new_summary, old_text_summary or old_summary.value])
            summary_sim = float(np.dot(vecs[0], vecs[1]))
        if name_sim >= PREDECESSOR_NAME_SIM or summary_sim >= PREDECESSOR_SUMMARY_SIM:
            deleted_bonus = 1.0 if p in res.deleted else 0.0
            scored.append((deleted_bonus, max(name_sim, summary_sim), p))
    scored.sort(reverse=True)
    return [p for _, _, p in scored[:5]]


def _old_first_sentences(ctx: AppContext, fid: str) -> str:
    """Heuristic summary of the stored version (same method as for the new file, so it compares fairly)."""
    chunks = R.chunks_of_file(ctx, fid)
    chunks.sort(key=lambda c: int(c["iri"].rsplit("-", 1)[1]))
    return H.first_sentences("\n\n".join(c["text"] for c in chunks[:3]), n=3) if chunks else ""


# ---- run --------------------------------------------------------------------------
def run_sync(ctx: AppContext, new_versions: dict[str, str] | None = None, progress: Progress | None = None) -> dict:
    """One Sync run (one Langfuse trace `sync` when tracing is on)."""
    progress = progress or (lambda f, m: None)
    new_versions = dict(new_versions or {})
    with tracing.trace("sync", input={"kb_dir": str(ctx.settings.kb_dir), "new_versions": new_versions},
                       as_type="chain") as root:
        out = _run_sync(ctx, new_versions, progress)
        if root:
            root.update(output=_sync_summary(out), metadata={k: out[k] for k in (
                "llm_calls", "similarity_links", "facts_added", "receipts_added", "conflicts", "superseded",
                "stale_receipts", "stale_facts", "table_rows", "unchanged")})
            root.trace_metadata(new=len(out["new"]), changed=len(out["changed"]), deleted=len(out["deleted"]),
                                llm_calls=out["llm_calls"], facts_added=out["facts_added"], conflicts=out["conflicts"])
        return out


def _sync_summary(out: dict) -> dict:
    return {"new": out["new"], "changed": out["changed"], "deleted": out["deleted"], "unchanged": out["unchanged"],
            "new_entities": len(out["new_entities"]), "similarity_links": out["similarity_links"],
            "table_rows": out["table_rows"], "facts_added": out["facts_added"], "conflicts": out["conflicts"],
            "superseded": out["superseded"], "graph_ids": out["graph_ids"], "changes": out["changes"][:100]}


def _run_sync(ctx: AppContext, new_versions: dict[str, str], progress: Progress) -> dict:
    with ctx.lock:
        problems = [p for p in ctx.settings.problems()]
        if problems:
            raise RuntimeError("Sync cannot run: " + " ".join(problems))
        progress(0.01, "Scanning files")
        res = scan(ctx)
        known = known_files(ctx)
        calls_before = ctx.llm.calls
        work = [("new", i) for i in res.new] + [("changed", i) for i in res.changed]
        total = len(work) + len(res.deleted) + 2
        step = 0
        ingested: dict[str, R.RecheckStats] = {}
        new_entities: list[str] = []
        processed_fids: list[str] = []

        # 1. ingest new and changed files (source + ingest graphs, embeddings)
        for kind, item in work:
            step += 1
            progress(step / total * 0.7, f"Ingesting {item.path} ({kind})")
            fid = V.file_id(item.path)
            if kind == "changed":
                retract_links_for_file(ctx, fid, V.STALE)
            with tracing.observation("ingest", input={"path": item.path, "kind": kind}) as sp:
                r = ingest_file(ctx, item, res.data[item.path], res.hashes[item.path])
                sp.update(output={"chunks": len(r.chunk_iris), "mentioned_entities": len(r.mentioned),
                                  "new_entities": len(r.created_entities), "llm_calls": r.llm_calls})
            new_entities += r.created_entities
            processed_fids.append(fid)

        # 2. deleted files: removed + hidden (new-version predecessors handled below)
        new_paths = {i.path for i in res.new}
        new_versions = {n: o for n, o in new_versions.items() if n in new_paths and o in known and o != n}
        predecessors = set(new_versions.values())
        run = R.SyncRun(ctx)
        stats = R.RecheckStats()
        if res.deleted:
            with tracing.observation("remove", input={"deleted": res.deleted}) as sp:
                for path in res.deleted:
                    step += 1
                    progress(step / total * 0.7, f"Removing {path}")
                    k = known[path]
                    ctx.store.set_status(k["iri"], V.REMOVED)
                    retract_links_for_file(ctx, k["fid"], V.REMOVED)
                    ctx.vectors.delete(ctx.vectors.find(lambda m, fid=k["fid"]: m.get("file_id") == fid))
                    if path not in predecessors:
                        stats.merge(R.handle_deleted(ctx, k["fid"]))
                sp.update(output={"removed": len(res.deleted), "stale_receipts": stats.stale_receipts,
                                  "stale_facts": stats.stale_facts})

        # 3. similarity links for everything ingested
        progress(0.75, "Linking similar chunks")
        with tracing.observation("similarity", input={"files": len(processed_fids)}) as sp:
            live_fids = {k["fid"] for k in known_files(ctx).values() if k["status"] == V.LIVE}
            links = link_files(ctx, processed_fids, live_fids)
            sp.update(output={"links": len(links)})

        # 3b. spreadsheet / table rows are relational already: load them into the graph now
        progress(0.77, "Loading spreadsheet rows into the graph")
        with tracing.observation("tables", input={"files": len(work)}) as sp:
            tables = load_tables(ctx, [V.file_id(i.path) for _, i in work])
            sp.update(output={"facts": tables["facts"], "graph_ids": tables["graph_ids"],
                              "new_entities": len(tables["entities"]), "changes": tables["changes"][:50]})

        # 4. re-checks
        progress(0.8, "Re-checking known facts")
        with tracing.observation("recheck", input={"files": [i.path for _, i in work]}) as sp:
            before = (stats.facts_added, stats.conflicts, stats.superseded, stats.stale_facts)
            for kind, item in work:
                fid = V.file_id(item.path)
                if kind == "changed":
                    stats.merge(R.recheck_file(ctx, run, fid, V.file_iri(fid)))
                elif item.path in new_versions:
                    old = known[new_versions[item.path]]
                    mark_new_version(ctx, fid, old["fid"])
                    stats.merge(R.recheck_file(ctx, run, fid, old["iri"]))
                    if new_versions[item.path] not in res.hashes:  # old file is gone
                        ctx.store.set_status(old["iri"], V.REMOVED)
                else:
                    stats.merge(R.recheck_file(ctx, run, fid, None))
            sp.update(output={"facts_added": stats.facts_added - before[0], "conflicts": stats.conflicts - before[1],
                              "superseded": stats.superseded - before[2], "stale_facts": stats.stale_facts - before[3],
                              "receipts_added": stats.receipts_added, "touched": len(stats.touched)})
        # Marks for files that are not new in this sync are ignored here
        # (POST /api/files/new-version handles already-synced files).

        progress(0.92, "Marking orphaned entities and unused terms")
        hidden = R.mark_orphans_and_unused(ctx)
        run.finish()
        ctx.vectors.save()
        changes = tables["changes"] + recheck_change_lines(ctx, stats)
        progress(1.0, "Sync finished")
        return {
            "new": [i.path for i in res.new],
            "changed": [i.path for i in res.changed],
            "deleted": res.deleted,
            "unchanged": res.unchanged,
            "graph_id": V.graph_id_of_run(run.run_id),
            "llm_calls": ctx.llm.calls - calls_before,
            "new_entities": new_entities,
            "similarity_links": len(links),
            "facts_added": stats.facts_added,
            "receipts_added": stats.receipts_added,
            "conflicts": stats.conflicts,
            "superseded": stats.superseded,
            "stale_receipts": stats.stale_receipts,
            "stale_facts": stats.stale_facts,
            "orphaned": hidden["orphaned"],
            "unused_terms": hidden["unused"],
            "table_rows": tables["facts"],
            "graph_ids": ([V.graph_id_of_run(run.run_id)] if run.run_id else []) + tables["graph_ids"],
            "changes": changes,
            "highlight": {
                "nodes": sorted({V.file_iri(f) for f in processed_fids} | set(new_entities) | set(tables["entities"])),
                "edges": sorted(stats.touched),
            },
        }


def mark_new_version(ctx: AppContext, new_fid: str, old_fid: str) -> None:
    ctx.store.set_value(V.file_iri(new_fid), V.kg("newVersionOf"), iri(V.file_iri(old_fid)), V.G_META)


def apply_new_version(ctx: AppContext, new_path: str, old_path: str) -> dict:
    """Mark an already-synced file as a new version of another; handled like a changed file."""
    with ctx.lock:
        known = known_files(ctx)
        if new_path not in known or old_path not in known:
            raise KeyError("both files must have been synced before")
        new, old = known[new_path], known[old_path]
        mark_new_version(ctx, new["fid"], old["fid"])
        run = R.SyncRun(ctx)
        stats = R.recheck_file(ctx, run, new["fid"], old["iri"])
        source = LocalFolderSource(ctx.settings.kb_dir)
        if old_path not in {i.path for i in source.list_items()}:
            ctx.store.set_status(old["iri"], V.REMOVED)
        hidden = R.mark_orphans_and_unused(ctx)
        run.finish()
        return {"graph_id": V.graph_id_of_run(run.run_id), "graph_ids": [V.graph_id_of_run(run.run_id)] if run.run_id else [],
                "superseded": stats.superseded, "conflicts": stats.conflicts,
                "orphaned": hidden["orphaned"]}


# ---- spreadsheet rows at Sync ----------------------------------------------------------------
TABLE_QUESTION = (
    "Record every data row of the table(s) in these chunks as an item: each row is one entity (named after "
    "what the row describes, e.g. 'Project Phoenix - Cloud hosting'), with one fact per column value. Link a "
    "cell to an existing entity when it names one (project, vendor, person). Header rows are not items."
)


def _sheet_chunks(ctx: AppContext, fid: str) -> list[dict]:
    rows = ctx.store.select(
        f"""SELECT ?c ?text WHERE {{ GRAPH <{V.g_source(fid)}> {{
              <{V.file_iri(fid)}> kg:hasChunk ?c . ?c kg:content ?text ; kg:sectionKind "sheet" }} }}"""
    )
    return [{"iri": r["c"].value, "file": V.file_iri(fid), "text": r["text"].value} for r in rows]


def load_tables(ctx: AppContext, fids: list[str]) -> dict:
    """Spreadsheet rows -> facts (one extraction per file with sheet chunks; same quote/value checks)."""
    from ..agent.extraction import Extractor
    from ..agent.hybrid import change_lines

    out = {"facts": 0, "graph_ids": [], "entities": [], "changes": []}
    for fid in fids:
        chunks = _sheet_chunks(ctx, fid)
        if not chunks:
            continue
        res = Extractor(ctx, TABLE_QUESTION, None, chunks, run_kind="sync").run()
        if not res.run_id:
            continue
        out["facts"] += len(res.created_facts)
        out["graph_ids"].append(V.graph_id_of_run(res.run_id))
        out["entities"] += res.new_entities
        out["changes"] += change_lines(ctx.store, res)
    return out


def recheck_change_lines(ctx: AppContext, stats: R.RecheckStats) -> list[str]:
    """What the re-checks changed about existing knowledge (new or changed facts, conflicts)."""
    from ..agent.hybrid import _fact_line

    lines = []
    for iri in sorted(stats.touched):
        f = F.get_fact(ctx.store, iri)
        if f is None:
            continue
        conflicts = [F.get_fact(ctx.store, c) for c in F.conflicts_of(ctx.store, iri)]
        conflicts = [c for c in conflicts if c is not None and c.status == V.LIVE]
        if f.status != V.LIVE:
            lines.append(f"No longer supported ({f.status}): {_fact_line(ctx.store, f)}")
        elif conflicts:
            lines += [f"Conflict: {_fact_line(ctx.store, f)} vs {_fact_line(ctx.store, c)}" for c in conflicts]
        else:
            lines.append(f"Updated: {_fact_line(ctx.store, f)}")
    return lines
