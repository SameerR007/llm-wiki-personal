"""Entities, facts, receipts, enrichment runs: the read/write helpers both pipelines share.

A *fact* is one triple (s, p, o) asserted in an enrichment graph, plus an rdf:Statement
node in the same graph. A *receipt* (kg:Receipt) is the quote + chunk + file backing a
fact; one fact can have many, and staleness is tracked per receipt.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import pyoxigraph as ox

from . import vocab as V
from .store import GraphStore, iri, lit, now_iso

NUMERIC_TYPES = {V.XSD + t for t in ("decimal", "integer", "double", "float", "int", "long")}


@dataclass
class Fact:
    iri: str
    s: str
    p: str
    o: ox.NamedNode | ox.Literal
    graph: str
    status: str


@dataclass
class Receipt:
    iri: str
    fact: str
    quote: str
    chunk: str
    file: str
    status: str
    graph: str

    def to_api(self) -> dict:
        return {"statement": self.fact, "quote": self.quote, "chunk": self.chunk, "file": self.file,
                "status": self.status, "receipt": self.iri, "graph": V.graph_short(self.graph)}


# ---- value helpers ------------------------------------------------------------
def same_value(a, b) -> bool:
    if isinstance(a, ox.NamedNode) or isinstance(b, ox.NamedNode):
        return isinstance(a, ox.NamedNode) and isinstance(b, ox.NamedNode) and a.value == b.value
    return norm_literal(a.value) == norm_literal(b.value)


def norm_literal(text: str) -> str:
    t = str(text).strip().lower()
    cleaned = t.replace(",", "").replace("€", "").replace("eur", "").replace("$", "").strip()
    try:
        return format(Decimal(cleaned).normalize(), "f")
    except (InvalidOperation, ValueError):
        return " ".join(t.split())


def make_literal(value, datatype: str | None) -> ox.Literal:
    dt = expand_datatype(datatype)
    if dt in NUMERIC_TYPES:
        cleaned = str(value).replace(",", "").replace("€", "").strip()
        try:
            Decimal(cleaned)
            return lit(cleaned, dt)
        except InvalidOperation:
            return lit(str(value))
    if dt and dt != V.XSD + "string":
        return lit(str(value), dt)
    return lit(str(value))


def expand_datatype(dt: str | None) -> str | None:
    if not dt:
        return None
    if dt.startswith("xsd:"):
        return V.XSD + dt[4:]
    return dt


def is_entity(x: str) -> bool:
    return x.startswith(V.RES + "ent/")


def chunk_file_id(chunk: str) -> str:
    return chunk[len(V.RES + "chunk/"):].rsplit("-", 1)[0]


# ---- labels & entities ----------------------------------------------------------
def label_of(store: GraphStore, node: str) -> str:
    v = store.value(node, V.RDFS_LABEL)
    return v.value if v is not None else V.local_name(node)


_GENERIC_TYPE_NAMES = {"Entity", "Concept", "Thing"}  # see ontology.GENERIC_CLASSES


def live_entities(store: GraphStore, include_pending_runs: tuple[str, ...] = ()) -> list[dict]:
    """All live entities with label, aliases and type (pending ones from `include_pending_runs` too)."""
    statuses = store.statuses()
    pending_ok = {V.g_enrich(r) for r in include_pending_runs}
    rows = store.select(
        f"""SELECT ?e ?label ?type ?tg ?alt ?g WHERE {{
              GRAPH ?g {{ ?e rdfs:label ?label . OPTIONAL {{ ?e skos:altLabel ?alt }} }}
              OPTIONAL {{ GRAPH ?tg {{ ?e a ?type }} }}
              FILTER(STRSTARTS(STR(?e), "{V.RES}ent/"))
            }}"""
    )
    review: dict[str, bool] = {}

    def type_ok(tg) -> bool:
        # a type added later by an enrichment (generic-type upgrade) counts once that run is accepted
        run = V.run_id_of(tg.value) if tg is not None else None
        if run is None or run in include_pending_runs:
            return True
        if run not in review:
            review[run] = store.review_status(run) == "accepted"
        return review[run]

    out: dict[str, dict] = {}
    for r in rows:
        e = r["e"].value
        st = statuses.get(e, V.LIVE)
        if st != V.LIVE and not (st == V.PENDING and r["g"].value in pending_ok):
            continue
        d = out.setdefault(e, {"iri": e, "label": r["label"].value, "aliases": [], "type": None})
        if r["type"] is not None and (d["type"] is None or d["type"] in _GENERIC_TYPE_NAMES) and type_ok(r["tg"]):
            # prefer a specific class over a generic fallback (Entity/Concept) added at ingest
            d["type"] = V.local_name(r["type"].value)
        if r["alt"] is not None and r["alt"].value not in d["aliases"] and r["alt"].value != d["label"]:
            d["aliases"].append(r["alt"].value)
    return list(out.values())


def new_entity_iri(store: GraphStore, label: str) -> str:
    """A fresh entity IRI; never reuses an existing one (hidden items are not revived)."""
    base = V.entity_iri(label)
    candidate, n = base, 2
    while store.quads(s=candidate) or store.quads(o=iri(candidate)):
        candidate = f"{base}_{n}"
        n += 1
    return candidate


# ---- enrichment runs (meta) --------------------------------------------------
def new_run_id(kind: str) -> str:
    prefix = "q" if kind == "query" else "sync"
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def create_run(store: GraphStore, run_id: str, kind: str, review_status: str,
               question: str | None = None, derived_from: list[str] = ()) -> str:
    g = V.g_enrich(run_id)
    m = V.G_META
    run = V.run_iri(run_id)
    quads = [
        (g, V.RDF_TYPE, iri(V.kg("EnrichmentGraph")), m),
        (g, V.kg("kind"), lit(kind), m),
        (g, V.kg("createdAt"), lit(now_iso(), V.XSD + "dateTime"), m),
        (g, V.kg("reviewStatus"), lit(review_status), m),
        (g, V.kg("generatedBy"), iri(run), m),
        (run, V.RDF_TYPE, iri(V.PROV + "Activity"), m),
        (run, V.kg("process"), lit("query agent" if kind == "query" else "sync re-check"), m),
    ]
    if question:
        quads.append((g, V.kg("triggeredBy"), iri(question), m))
    for src in derived_from:
        quads.append((g, V.PROV_DERIVED, iri(src), m))
    store.add_many(quads)
    return g


def add_derived_from(store: GraphStore, run_id: str, sources: list[str]) -> None:
    g = V.g_enrich(run_id)
    for src in sources:
        store.add(g, V.PROV_DERIVED, iri(src), V.G_META)


def runs(store: GraphStore) -> list[dict]:
    rows = store.select(
        f"""SELECT ?g ?kind ?created ?review ?q WHERE {{
              GRAPH <{V.G_META}> {{
                ?g a kg:EnrichmentGraph ; kg:kind ?kind ; kg:createdAt ?created ; kg:reviewStatus ?review .
                OPTIONAL {{ ?g kg:triggeredBy ?q }}
              }}
            }} ORDER BY DESC(?created)"""
    )
    out = []
    for r in rows:
        g = r["g"].value
        q = r["q"].value if r["q"] else None
        qtext = store.value(q, V.kg("text"), V.G_QUESTIONS).value if q and store.value(q, V.kg("text"), V.G_QUESTIONS) else None
        out.append({
            "graph_id": V.graph_short(g),
            "run_id": V.run_id_of(g),
            "kind": r["kind"].value,
            "question": qtext,
            "question_iri": q,
            "created_at": r["created"].value,
            "review_status": r["review"].value,
            "triple_count": len(store.quads(g=g)),
        })
    return out


# ---- facts ---------------------------------------------------------------------
def _fact_from_stmt(store: GraphStore, stmt: str, statuses: dict | None = None) -> Fact | None:
    qs = store.quads(s=stmt, p=V.RDF_TYPE, o=iri(V.RDF_STATEMENT))
    if not qs:
        return None
    g = qs[0].graph_name.value
    og = store.value(stmt, V.kg("originalGraph"), g)
    s = store.value(stmt, V.RDF_SUBJECT, g)
    p = store.value(stmt, V.RDF_PREDICATE, g)
    o = store.value(stmt, V.RDF_OBJECT, g)
    if s is None or p is None or o is None:
        return None
    st = (statuses or {}).get(stmt) if statuses is not None else store.status(stmt)
    return Fact(stmt, s.value, p.value, o, og.value if og is not None else g, st or V.LIVE)


def _g(row) -> str:
    return row["og"].value if row.get("og") is not None else row["g"].value


def get_fact(store: GraphStore, stmt: str) -> Fact | None:
    return _fact_from_stmt(store, stmt)


def all_facts(store: GraphStore, statuses_filter: tuple[str, ...] | None = None) -> list[Fact]:
    statuses = store.statuses()
    rows = store.select(
        """SELECT ?st ?s ?p ?o ?g ?og WHERE { GRAPH ?g { ?st a rdf:Statement ; rdf:subject ?s ; rdf:predicate ?p ; rdf:object ?o
             OPTIONAL { ?st kg:originalGraph ?og } } }"""
    )
    out = []
    for r in rows:
        st = statuses.get(r["st"].value, V.LIVE)
        if statuses_filter is None or st in statuses_filter:
            out.append(Fact(r["st"].value, r["s"].value, r["p"].value, r["o"], _g(r), st))
    return out


def facts_about(store: GraphStore, subject: str, statuses_ok=(V.LIVE,)) -> list[Fact]:
    statuses = store.statuses()
    rows = store.select(
        f"""SELECT ?st ?p ?o ?g ?og WHERE {{ GRAPH ?g {{ ?st a rdf:Statement ; rdf:subject <{subject}> ; rdf:predicate ?p ; rdf:object ?o
              OPTIONAL {{ ?st kg:originalGraph ?og }} }} }}"""
    )
    return [
        Fact(r["st"].value, subject, r["p"].value, r["o"], _g(r), statuses.get(r["st"].value, V.LIVE))
        for r in rows
        if statuses.get(r["st"].value, V.LIVE) in statuses_ok
    ]


def find_facts(store: GraphStore, s: str, p: str, o=None, statuses_ok=(V.LIVE,)) -> list[Fact]:
    return [f for f in facts_about(store, s, statuses_ok) if f.p == p and (o is None or same_value(f.o, o))]


def receipts_of(store: GraphStore, stmt: str, statuses_ok: tuple[str, ...] | None = None) -> list[Receipt]:
    statuses = store.statuses()
    rows = store.select(
        f"""SELECT ?r ?q ?c ?f ?g WHERE {{ GRAPH ?g {{ ?r kg:receiptOf <{stmt}> ; kg:evidence ?q ; kg:fromChunk ?c ; kg:fromFile ?f }} }}"""
    )
    out = []
    for r in rows:
        st = statuses.get(r["r"].value, V.LIVE)
        if statuses_ok is None or st in statuses_ok:
            out.append(Receipt(r["r"].value, stmt, r["q"].value, r["c"].value, r["f"].value, st, r["g"].value))
    return out


def receipts_from_file(store: GraphStore, file_iri: str, statuses_ok=(V.LIVE,)) -> list[Receipt]:
    statuses = store.statuses()
    rows = store.select(
        f"""SELECT ?r ?st ?q ?c ?g WHERE {{ GRAPH ?g {{ ?r kg:receiptOf ?st ; kg:evidence ?q ; kg:fromChunk ?c ; kg:fromFile <{file_iri}> }} }}"""
    )
    return [
        Receipt(r["r"].value, r["st"].value, r["q"].value, r["c"].value, file_iri, statuses.get(r["r"].value, V.LIVE), r["g"].value)
        for r in rows
        if statuses.get(r["r"].value, V.LIVE) in statuses_ok
    ]


def add_fact(store: GraphStore, run_id: str, s: str, p: str, o, status: str = V.LIVE) -> Fact:
    """Assert (s p o) in enrich/<run_id> with its statement node."""
    g = V.g_enrich(run_id)
    obj_key = o.value if isinstance(o, ox.NamedNode) else f"{o.value}^^{o.datatype.value if o.datatype else ''}"
    stmt = V.stmt_iri(V.short_hash(s, p, obj_key, run_id, n=16))
    store.add_many([
        (s, p, o, g),
        (stmt, V.RDF_TYPE, iri(V.RDF_STATEMENT), g),
        (stmt, V.RDF_SUBJECT, iri(s), g),
        (stmt, V.RDF_PREDICATE, iri(p), g),
        (stmt, V.RDF_OBJECT, o, g),
        (stmt, V.kg("createdAt"), lit(now_iso(), V.XSD + "dateTime"), g),
    ])
    if status != V.LIVE:
        store.set_status(stmt, status)
    if status == V.LIVE and store.status(p) == V.UNUSED:
        store.set_status(p, V.LIVE)
    return Fact(stmt, s, p, o, g, status)


def add_receipt(store: GraphStore, run_id: str, fact: str, chunk: str, quote: str, status: str = V.LIVE) -> str:
    g = V.g_enrich(run_id)
    file = V.file_iri(chunk_file_id(chunk))
    rid = V.stmt_iri(V.short_hash(fact, chunk, quote, run_id, n=16) + "-r")
    store.add_many([
        (rid, V.RDF_TYPE, iri(V.kg("Receipt")), g),
        (rid, V.kg("receiptOf"), iri(fact), g),
        (rid, V.kg("evidence"), lit(quote), g),
        (rid, V.kg("fromChunk"), iri(chunk), g),
        (rid, V.kg("fromFile"), iri(file), g),
        (fact, V.kg("hasReceipt"), iri(rid), g),
    ])
    if status != V.LIVE:
        store.set_status(rid, status)
    return rid


def set_fact_status(store: GraphStore, fact: Fact, status: str) -> None:
    """Change a fact's status; retract its asserted triple when it stops being live."""
    if fact.status == status:
        return
    store.set_status(fact.iri, status)
    asserted = ox.Quad(iri(fact.s), iri(fact.p), fact.o, iri(fact.graph))
    if status in (V.LIVE, V.PENDING):
        store.raw.add(asserted)
        _move_statement(store, fact, to_meta=False)
    elif status != V.REJECTED:  # a rejected graph is excluded as a whole; keep it intact
        store.raw.remove(asserted)
        _move_statement(store, fact, to_meta=True)
    fact.status = status


def _move_statement(store: GraphStore, fact: Fact, to_meta: bool) -> None:
    """Hidden facts keep their rdf:Statement node (history) in the meta graph, out of chat's reach."""
    src, dst = (fact.graph, V.G_META) if to_meta else (V.G_META, fact.graph)
    quads = [q for q in store.quads(s=fact.iri, g=src) if q.predicate.value != V.kg("originalGraph")]
    if not quads:
        return
    for q in quads:
        store.remove_quad(q)
        store.add(fact.iri, q.predicate.value, q.object, dst)
    if to_meta:
        store.set_value(fact.iri, V.kg("originalGraph"), iri(fact.graph), V.G_META)
    else:
        store.remove_pattern(fact.iri, V.kg("originalGraph"), None, V.G_META)


def refresh_liveness(store: GraphStore, fact: Fact) -> None:
    """A live fact with no live receipts left becomes stale."""
    if fact.status != V.LIVE:
        return
    if not receipts_of(store, fact.iri, (V.LIVE,)):
        set_fact_status(store, fact, V.STALE)


def link_conflict(store: GraphStore, run_id: str, a: str, b: str) -> None:
    g = V.g_enrich(run_id)
    if not store.quads(s=a, p=V.kg("conflictsWith"), o=iri(b)) and not store.quads(s=b, p=V.kg("conflictsWith"), o=iri(a)):
        store.add(a, V.kg("conflictsWith"), iri(b), g)


def conflicts_of(store: GraphStore, stmt: str) -> list[str]:
    out = [q.object.value for q in store.quads(s=stmt, p=V.kg("conflictsWith"))]
    out += [q.subject.value for q in store.quads(p=V.kg("conflictsWith"), o=iri(stmt))]
    return [x for x in dict.fromkeys(out) if store.is_live(x)]
