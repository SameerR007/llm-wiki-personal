"""Accept / reject enrichment graphs (review queue when auto-accept is off)."""
from __future__ import annotations

from . import facts as F
from . import vocab as V
from .store import GraphStore, iri, lit


def _members(store: GraphStore, run_id: str) -> dict[str, list[str]]:
    g = V.g_enrich(run_id)
    statements = [q.subject.value for q in store.quads(p=V.RDF_TYPE, o=iri(V.RDF_STATEMENT), g=g)]
    receipts = [q.subject.value for q in store.quads(p=V.RDF_TYPE, o=iri(V.kg("Receipt")), g=g)]
    entities = []
    for q in store.quads(p=V.RDF_TYPE, g=g):
        s = q.subject.value
        if F.is_entity(s) and not any(x.graph_name.value != g for x in store.quads(s=s, p=V.RDF_TYPE)):
            entities.append(s)  # created by this graph
    terms = [q.subject.value for q in store.quads(p=V.kg("proposedBy"), o=iri(g), g=V.G_META)]
    return {"statements": statements, "receipts": receipts, "entities": sorted(set(entities)), "terms": terms}


def accept(store: GraphStore, run_id: str) -> None:
    g = V.g_enrich(run_id)
    if not store.quads(s=g, g=V.G_META):
        raise KeyError(run_id)
    with store.lock:
        store.set_value(g, V.kg("reviewStatus"), lit("accepted"), V.G_META)
        store.set_status(g, V.LIVE)
        m = _members(store, run_id)
        for stmt in m["statements"]:
            fact = F.get_fact(store, stmt)
            if fact and fact.status != V.LIVE:
                F.set_fact_status(store, fact, V.LIVE)
        for x in m["receipts"] + m["entities"]:
            if store.status(x) != V.LIVE:
                store.set_status(x, V.LIVE)
        for term in m["terms"]:
            store.set_status(term, V.LIVE)
            # move the definition into the ontology graph
            for q in store.quads(s=term, g=g):
                store.add(term, q.predicate.value, q.object, V.G_ONTOLOGY)
            store.remove_pattern(term, V.kg("termStatus"), None, g)
            store.set_value(term, V.kg("termStatus"), lit("accepted"), V.G_ONTOLOGY)


def reject(store: GraphStore, run_id: str) -> None:
    g = V.g_enrich(run_id)
    if not store.quads(s=g, g=V.G_META):
        raise KeyError(run_id)
    with store.lock:
        store.set_value(g, V.kg("reviewStatus"), lit("rejected"), V.G_META)
        store.set_status(g, V.REJECTED)
        m = _members(store, run_id)
        for stmt in m["statements"]:
            store.set_status(stmt, V.REJECTED)  # graph is excluded, so no retraction needed
        touched = set()
        for r in m["receipts"]:
            store.set_status(r, V.REJECTED)
            target = store.value(r, V.kg("receiptOf"), g)
            if target is not None:
                touched.add(target.value)
        for stmt in touched:
            fact = F.get_fact(store, stmt)
            if fact and fact.graph != g:
                F.refresh_liveness(store, fact)
        for x in m["entities"] + m["terms"]:
            store.set_status(x, V.REJECTED)
