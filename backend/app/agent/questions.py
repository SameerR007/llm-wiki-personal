"""Questions graph: every question stored exactly as asked, with what it did."""
from __future__ import annotations

import uuid

from ..graph import vocab as V
from ..graph.store import GraphStore, iri, lit, now_iso


def record_question(store: GraphStore, text: str) -> str:
    qid = "q" + uuid.uuid4().hex[:10]
    q = V.question_iri(qid)
    g = V.G_QUESTIONS
    store.add_many([
        (q, V.RDF_TYPE, iri(V.kg("Question")), g),
        (q, V.kg("text"), lit(text), g),
        (q, V.RDFS_LABEL, lit(text if len(text) <= 80 else text[:79] + "…"), g),
        (q, V.kg("askedAt"), lit(now_iso(), V.XSD + "dateTime"), g),
    ])
    return q


def set_outcome(store: GraphStore, question: str, outcome: str, created_graph: str | None = None,
                created_facts: list[str] = (), used_facts: list[str] = ()) -> None:
    g = V.G_QUESTIONS
    store.set_value(question, V.kg("outcome"), lit(outcome), g)
    if created_graph:
        store.add(question, V.kg("createdGraph"), iri(created_graph), g)
    for f in created_facts:
        store.add(question, V.kg("createdFact"), iri(f), g)
    for f in used_facts:
        store.add(question, V.kg("usedFact"), iri(f), g)
    if not created_facts and not used_facts:
        store.set_value(question, V.kg("createdOrUsedNone"), lit(True), g)
