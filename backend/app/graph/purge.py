"""Purge hidden items: the one deliberate deletion. Preview counts, optional cutoff, backup first."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import facts as F
from . import vocab as V
from .store import GraphStore, iri

PURGE_KINDS = (V.STALE, V.SUPERSEDED, V.REMOVED, V.ORPHANED, V.UNUSED, V.REJECTED)


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def hidden_items(store: GraphStore, before: str | None = None) -> dict[str, list[str]]:
    cutoff = _parse(before)
    out: dict[str, list[str]] = {k: [] for k in PURGE_KINDS}
    for item, status in store.statuses().items():
        if status not in out:
            continue
        if cutoff is not None:
            changed = _parse(store.status_changed_at(item))
            if changed is None or changed >= cutoff:
                continue
        out[status].append(item)
    return out


def preview(store: GraphStore, before: str | None = None) -> dict:
    return {"counts": {k: len(v) for k, v in hidden_items(store, before).items()}}


def purge(store: GraphStore, backup_dir: Path, before: str | None = None, backup: bool = True, vectors=None) -> dict:
    with store.lock:
        items = hidden_items(store, before)
        backup_path = None
        if backup:
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = Path(backup_dir) / f"backup-{ts}.trig"
            store.dump_trig(backup_path)
        for status, nodes in items.items():
            for node in nodes:
                _delete_item(store, node, vectors)
        out = {"deleted": {k: len(v) for k, v in items.items()}}
        if backup_path:
            out["backup_path"] = str(backup_path)
        return out


def _delete_item(store: GraphStore, node: str, vectors) -> None:
    graphs = set(store.graphs())
    if V.run_id_of(node) and node in graphs:  # a rejected enrichment graph
        store.drop_graph(node)
        store.remove_pattern(s=node)
        store.remove_pattern(o=iri(node), g=V.G_META)
        return
    if node.startswith(V.RES + "file/"):
        fid = node[len(V.RES + "file/"):]
        store.drop_graph(V.g_source(fid))
        store.drop_graph(V.g_ingest(fid))
        prefix = V.RES + f"chunk/{fid}-"
        for q in store.quads(g=V.G_SIMILARITY):
            if q.subject.value.startswith(prefix) or (hasattr(q.object, "value") and str(q.object.value).startswith(prefix)):
                store.remove_quad(q)
        if vectors is not None:
            vectors.delete(vectors.find(lambda m: m.get("file_id") == fid))
            vectors.save()
    if store.quads(s=node, p=V.RDF_TYPE, o=iri(V.RDF_STATEMENT)):
        fact = F.get_fact(store, node)
        if fact is not None:
            store.remove_pattern(fact.s, fact.p, fact.o, fact.graph)  # asserted triple (if still there)
        for r in F.receipts_of(store, node):
            store.remove_pattern(s=r.iri)
            store.remove_pattern(o=iri(r.iri))
    if F.is_entity(node):
        for f in F.facts_about(store, node, statuses_ok=tuple(V.ALL_STATUSES)):
            if f.status != V.LIVE:
                _delete_item(store, f.iri, vectors)
    store.remove_pattern(s=node)
    store.remove_pattern(o=iri(node))
