"""Describe matched entities (live only) and matched classes for SPARQL writing; group neighbourhoods."""
from __future__ import annotations

import pyoxigraph as ox

from ..graph import facts as F
from ..graph import vocab as V
from ..graph.store import GraphStore
from ..llm.heuristics import content_tokens

MAX_PER_ENTITY = 40


def _ok(store: GraphStore, fact: F.Fact, runs: tuple[str, ...]) -> bool:
    return fact.status == V.LIVE or (fact.status == V.PENDING and V.run_id_of(fact.graph) in runs)


def _facts(store, subject, runs):
    return [f for f in F.facts_about(store, subject, statuses_ok=(V.LIVE, V.PENDING)) if _ok(store, f, runs)]


def _incoming(store, obj, runs):
    statuses = store.statuses()
    rows = store.select(
        f"""SELECT ?st ?s ?p ?g WHERE {{ GRAPH ?g {{ ?st a rdf:Statement ; rdf:subject ?s ; rdf:predicate ?p ; rdf:object <{obj}> }} }}"""
    )
    out = []
    for r in rows:
        f = F.Fact(r["st"].value, r["s"].value, r["p"].value, ox.NamedNode(obj), r["g"].value,
                   statuses.get(r["st"].value, V.LIVE))
        if _ok(store, f, runs):
            out.append(f)
    return out


def _entry(store, f: F.Fact, hop: int) -> dict:
    d = {"s": f.s, "s_label": F.label_of(store, f.s), "p": f.p, "p_label": F.label_of(store, f.p), "hop": hop, "fact": True}
    if isinstance(f.o, ox.NamedNode):
        d.update(o=f.o.value, o_label=F.label_of(store, f.o.value))
    else:
        d.update(value=f.o.value, datatype=f.o.datatype.value if f.o.datatype is not None else None)
    return d


def describe(store: GraphStore, entities: list[str], classes: list[str], question: str,
             runs: tuple[str, ...] = (), hops: int = 2) -> list[dict]:
    """Facts around the matched entities (hop 1 both directions; hop 2 = neighbours' own facts
    when hops=2) plus a property summary of the matched classes."""
    q_tokens = set(content_tokens(question))
    out: list[dict] = []
    for e in entities:
        entries: list[dict] = []
        etype = None
        for q in store.quads(s=e, p=V.RDF_TYPE):
            if q.object.value.startswith(V.KG):
                etype = q.object.value
        entries.append({"s": e, "s_label": F.label_of(store, e), "p": V.RDF_TYPE, "o": etype, "fact": False, "hop": 0})
        n_mentions = len({q.subject.value for q in store.quads(p=V.kg("mentions"), o=ox.NamedNode(e))})
        if n_mentions:
            entries.append({"s": "?chunk", "p": V.kg("mentions"), "o": e, "fact": False, "hop": 0,
                            "note": f"{n_mentions} chunk(s) mention this entity; chunks belong to files via kg:hasChunk"})
        hop1 = _facts(store, e, runs) + _incoming(store, e, runs)
        neighbours = set()
        for f in hop1:
            entries.append(_entry(store, f, 1))
            other = f.o.value if f.s == e and isinstance(f.o, ox.NamedNode) else (f.s if f.s != e else None)
            if other and F.is_entity(other):
                neighbours.add(other)
        for n in sorted(neighbours) if hops >= 2 else []:
            for f in _facts(store, n, runs):
                entries.append(_entry(store, f, 2))
        if len(entries) > MAX_PER_ENTITY:
            # hub entity: keep entries whose property best matches the question
            def score(d):
                return len(q_tokens & set(content_tokens(d.get("p_label", "") + " " + str(d.get("o_label", "")))))
            entries = sorted(entries, key=lambda d: (-score(d), d["hop"]))[:MAX_PER_ENTITY]
        out += entries
    for c in classes:
        rows = store.select(
            f"""SELECT ?p (COUNT(?x) AS ?n) (SAMPLE(?o) AS ?example) WHERE {{ ?x a <{c}> . ?x ?p ?o }} GROUP BY ?p""",
            graphs=store.live_data_graphs(runs),
        )
        for r in rows:
            p = r["p"].value
            if p in (V.RDF_TYPE,):
                continue
            out.append({"class": c, "class_label": F.label_of(store, c), "p": p, "p_label": F.label_of(store, p),
                        "instances_using": int(r["n"].value), "example": r["example"].value if r["example"] else None,
                        "fact": p not in V.STRUCTURAL_PREDICATES})
    return out


# ---- neighbourhood (route exploration) ---------------------------------------------------
LABELS_WHEN_AT_MOST = 6


def neighbourhood(store: GraphStore, frontier: list[str], runs: tuple[str, ...] = (),
                  visited: set[str] | None = None) -> tuple[list[dict], dict[str, list[str]]]:
    """The actual neighbours of `frontier` entities, grouped by (from, direction, property, other
    class) with counts, e.g. "Bluewave (Organization) <-signedBy- 240 Contract". Labels are listed
    only for small groups. With a large frontier, "from" is the frontier entities' class instead of
    each entity. Returns (groups for the prompt, group id -> unvisited member iris for expansion).
    Entities already in `visited` are not offered for expansion again (no loops)."""
    from ..graph.schema_map import class_name, classes_of

    visited = visited if visited is not None else set()
    per_entity = len(frontier) <= 3

    def cls(x: str) -> str:
        return ", ".join(class_name(c) for c in classes_of(store, x, runs))

    groups: dict[tuple, dict] = {}

    def group(e: str, direction: str, p: str, other_cls: str) -> dict:
        src = e if per_entity else cls(e)
        g = groups.setdefault((src, direction, p, other_cls), {"members": [], "values": [], "sources": set()})
        g["sources"].add(e)
        return g

    for e in frontier:
        for f in _facts(store, e, runs):
            if isinstance(f.o, ox.NamedNode):
                g = group(e, "out", f.p, cls(f.o.value))
                if f.o.value not in g["members"]:
                    g["members"].append(f.o.value)
            else:
                group(e, "out", f.p, "value")["values"].append(f.o.value)
        for f in _incoming(store, e, runs):
            g = group(e, "in", f.p, cls(f.s))
            if f.s not in g["members"]:
                g["members"].append(f.s)
    out, members = [], {}
    for n, ((src, direction, p, other_cls), g) in enumerate(sorted(groups.items(), key=lambda kv: kv[0])):
        gid = f"g{n + 1}"
        if per_entity:
            frm = f"{F.label_of(store, src)} ({cls(src)})"
        else:
            frm = f"{len(g['sources'])} {src}"
        count = len(g["members"]) or len(g["values"])
        arrow = f"-{V.local_name(p)}->" if direction == "out" else f"<-{V.local_name(p)}-"
        d = {"id": gid, "direction": direction, "property": p, "count": count,
             "line": f"{frm} {arrow} {count} {other_cls}"}
        if per_entity:
            d["from"] = src
        if g["values"]:
            d["values"] = g["values"][:LABELS_WHEN_AT_MOST]
        if g["members"] and len(g["members"]) <= LABELS_WHEN_AT_MOST:
            d["members"] = [{"iri": m, "label": F.label_of(store, m)} for m in g["members"]]
        fresh = [m for m in g["members"] if m not in visited]
        if fresh:
            members[gid] = fresh
        out.append(d)
    return out, members
