"""Sync re-checks of known facts (spec "Ingest flow": new, changed, deleted files).

- New file: for each entity it mentions that already has facts, re-read those known
  properties from this file only. Same value -> new receipt. Different value -> new fact
  + kg:conflictsWith; the old fact stays live (its file still exists).
- Changed file (or a new version of an old file): same re-check, but the old version's
  receipts are compared per receipt. Same value -> fresh receipt (old one stale). New value
  -> new fact; the old fact is superseded only if this file was its only receipt, else
  both stay live and conflict. Value gone -> only this file's receipt goes stale.
- Deleted file: its receipts go stale; facts left without live receipts go stale.

All new facts, receipts and conflict links land in one sync enrichment graph.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pyoxigraph as ox

from ..graph import facts as F
from ..graph import vocab as V
from ..graph.store import iri
from ..llm import heuristics as H
from ..llm import tasks
from ..state import AppContext


@dataclass
class RecheckStats:
    receipts_added: int = 0
    facts_added: int = 0
    conflicts: int = 0
    superseded: int = 0
    stale_receipts: int = 0
    stale_facts: int = 0
    llm_calls: int = 0
    touched: set[str] = field(default_factory=set)  # statement IRIs created/changed

    def merge(self, o: "RecheckStats") -> None:
        for k in ("receipts_added", "facts_added", "conflicts", "superseded", "stale_receipts", "stale_facts", "llm_calls"):
            setattr(self, k, getattr(self, k) + getattr(o, k))
        self.touched |= o.touched


class SyncRun:
    """Lazily creates the sync enrichment graph the first time something is written."""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.run_id: str | None = None
        self.sources: set[str] = set()

    def ensure(self) -> str:
        if self.run_id is None:
            self.run_id = F.new_run_id("sync")
            F.create_run(self.ctx.store, self.run_id, "sync", "accepted")
        return self.run_id

    def finish(self) -> None:
        if self.run_id and self.sources:
            F.add_derived_from(self.ctx.store, self.run_id, sorted(self.sources))


def chunks_of_file(ctx: AppContext, fid: str) -> list[dict]:
    rows = ctx.store.select(
        f"""SELECT ?c ?text WHERE {{ GRAPH <{V.g_source(fid)}> {{ <{V.file_iri(fid)}> kg:hasChunk ?c . ?c kg:content ?text }} }}"""
    )
    return [{"iri": r["c"].value, "text": r["text"].value} for r in rows]


def mentioned_in_file(ctx: AppContext, fid: str) -> dict[str, set[str]]:
    """entity -> chunk IRIs of this file that mention it (current ingest graph)."""
    out: dict[str, set[str]] = {}
    for q in ctx.store.quads(p=V.kg("mentions"), g=V.g_ingest(fid)):
        out.setdefault(q.object.value, set()).add(q.subject.value)
    return out


def quote_ok(quote: str | None, chunk_text: str) -> bool:
    return bool(quote) and H.norm_ws(quote) in H.norm_ws(chunk_text)


def _display(ctx: AppContext, o) -> str:
    return F.label_of(ctx.store, o.value) if isinstance(o, ox.NamedNode) else o.value


def recheck_file(ctx: AppContext, run: SyncRun, fid: str, old_file: str | None) -> RecheckStats:
    """Re-check known properties against file `fid`.

    old_file: IRI of the file whose earlier receipts are compared (the same file when it
    changed, the predecessor for a new version, None for a brand-new file).
    """
    store, stats = ctx.store, RecheckStats()
    file_iri = V.file_iri(fid)
    old_receipts = F.receipts_from_file(store, old_file) if old_file else []
    old_ids = {r.iri for r in old_receipts}
    handled: set[str] = set()

    chunks = {c["iri"]: c["text"] for c in chunks_of_file(ctx, fid)}
    mentions = mentioned_in_file(ctx, fid)
    entities = set(mentions)
    for r in old_receipts:
        fact = F.get_fact(store, r.fact)
        if fact:
            entities.add(fact.s)

    path = store.value(file_iri, V.kg("path"))
    path = path.value if path is not None else fid

    for ent in sorted(entities):
        live = F.facts_about(store, ent)
        if not live:
            continue
        props: dict[str, list[F.Fact]] = {}
        for f in live:
            props.setdefault(f.p, []).append(f)
        ent_chunks = [c for c in mentions.get(ent, set()) if c in chunks]
        results: dict[str, dict] = {}
        if ent_chunks:
            payload_props = [
                {"iri": p, "label": F.label_of(store, p), "values": [_display(ctx, f.o) for f in fs]}
                for p, fs in props.items()
            ]
            before = ctx.llm.calls
            out = tasks.recheck(
                ctx.llm, path, {"iri": ent, "label": F.label_of(store, ent)}, payload_props,
                [{"id": c, "text": chunks[c]} for c in sorted(ent_chunks)],
            )
            stats.llm_calls += ctx.llm.calls - before
            results = {r["property"]: r for r in out}
        for p, facts in props.items():
            r = results.get(p) or {"stated": False}
            _apply(ctx, run, stats, ent, p, facts, r, chunks, file_iri, old_ids, handled)

    # Old-version receipts nobody re-confirmed: stale (value gone from this file).
    for r in old_receipts:
        if r.iri not in handled and store.status(r.iri) == V.LIVE:
            _stale_receipt(ctx, stats, r.iri, r.fact)
    run.sources.add(file_iri)
    return stats


def _apply(ctx, run, stats, ent, p, facts, r, chunks, file_iri, old_ids, handled):
    store = ctx.store
    stated = bool(r.get("stated")) and r.get("chunk") in chunks and quote_ok(r.get("quote"), chunks.get(r.get("chunk"), ""))
    old_by_fact = {f.iri: [x for x in F.receipts_of(store, f.iri, (V.LIVE,)) if x.iri in old_ids] for f in facts}
    if not stated:
        for f in facts:
            for rec in old_by_fact[f.iri]:
                handled.add(rec.iri)
                _stale_receipt(ctx, stats, rec.iri, f.iri)
        return

    value = str(r.get("value") or "")
    obj = _value_term(ctx, facts, value)
    if obj is None:
        return
    match = next((f for f in facts if F.same_value(f.o, obj)), None)
    chunk, quote = r["chunk"], r["quote"]

    if match is not None:
        target = match
        already = [x for x in F.receipts_of(store, match.iri, (V.LIVE,))
                   if x.chunk == chunk and x.iri not in old_ids and H.norm_ws(x.quote) == H.norm_ws(quote)]
        if not already:
            F.add_receipt(store, run.ensure(), match.iri, chunk, quote)
            stats.receipts_added += 1
            stats.touched.add(match.iri)
        for rec in old_by_fact[match.iri]:  # replaced by the fresh receipt
            handled.add(rec.iri)
            store.set_status(rec.iri, V.STALE)
            stats.stale_receipts += 1
    else:
        target = F.add_fact(store, run.ensure(), ent, p, obj)
        F.add_receipt(store, run.ensure(), target.iri, chunk, quote)
        stats.facts_added += 1
        stats.receipts_added += 1
        stats.touched.add(target.iri)

    for f in facts:
        if f.iri == target.iri:
            continue
        olds = old_by_fact[f.iri]
        for rec in olds:
            handled.add(rec.iri)
            store.set_status(rec.iri, V.STALE)
            stats.stale_receipts += 1
        if olds and not F.receipts_of(store, f.iri, (V.LIVE,)):
            # this file was the old fact's only receipt -> superseded
            F.set_fact_status(store, f, V.SUPERSEDED)
            store.add(f.iri, V.kg("supersededBy"), iri(target.iri), V.g_enrich(run.ensure()))
            stats.superseded += 1
            stats.touched.add(f.iri)
        elif f.status == V.LIVE:
            # other current files still back the old value: both stay live, linked as conflicting
            if not F.conflicts_of(store, f.iri) or target.iri not in F.conflicts_of(store, f.iri):
                F.link_conflict(store, run.ensure(), target.iri, f.iri)
                stats.conflicts += 1
            stats.touched.add(f.iri)


def _value_term(ctx, facts, value: str):
    """Build the object term for a re-checked value, typed like the known facts."""
    sample = facts[0].o
    if isinstance(sample, ox.NamedNode):
        for e in F.live_entities(ctx.store):
            if value.strip().lower() in [e["label"].lower(), *(a.lower() for a in e["aliases"])]:
                return iri(e["iri"])
        for f in facts:
            if F.label_of(ctx.store, f.o.value).lower() == value.strip().lower():
                return f.o
        return None  # an unknown entity: re-checks never create entities
    dt = sample.datatype.value if sample.datatype is not None else None
    return F.make_literal(value, dt)


def _stale_receipt(ctx, stats, receipt: str, fact_iri: str) -> None:
    store = ctx.store
    if store.status(receipt) != V.LIVE:
        return
    store.set_status(receipt, V.STALE)
    stats.stale_receipts += 1
    fact = F.get_fact(store, fact_iri)
    if fact and fact.status == V.LIVE and not F.receipts_of(store, fact.iri, (V.LIVE,)):
        F.set_fact_status(store, fact, V.STALE)
        stats.stale_facts += 1
        stats.touched.add(fact.iri)


def handle_deleted(ctx: AppContext, fid: str) -> RecheckStats:
    stats = RecheckStats()
    for r in F.receipts_from_file(ctx.store, V.file_iri(fid)):
        _stale_receipt(ctx, stats, r.iri, r.fact)
    return stats


def mark_orphans_and_unused(ctx: AppContext) -> dict:
    """Entities no live chunk mentions -> orphaned; non-core properties no live fact uses -> unused."""
    store = ctx.store
    statuses = store.statuses()
    live_graphs = set(store.live_data_graphs())
    mentioned: set[str] = set()
    for q in store.quads(p=V.kg("mentions")):
        g = q.graph_name.value
        if g not in live_graphs:
            continue
        chunk = q.subject.value
        if statuses.get(V.file_iri(F.chunk_file_id(chunk)), V.LIVE) != V.LIVE:
            continue
        mentioned.add(q.object.value)
    orphaned = []
    for e in F.live_entities(store):
        if e["iri"] not in mentioned:
            store.set_status(e["iri"], V.ORPHANED)
            orphaned.append(e["iri"])

    used = {f.p for f in F.all_facts(store, (V.LIVE, V.PENDING))}
    unused = []
    from ..graph.ontology import live_properties

    for prop in live_properties(store):
        if prop["iri"] not in used:
            store.set_status(prop["iri"], V.UNUSED)
            unused.append(prop["iri"])
    return {"orphaned": orphaned, "unused": unused}
