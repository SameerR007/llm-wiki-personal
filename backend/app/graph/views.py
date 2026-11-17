"""Node / Edge / NodeDetail views for the API and the query stream (shapes per IMPLEMENTATION.md)."""
from __future__ import annotations

import pyoxigraph as ox

from . import facts as F
from . import vocab as V
from .store import GraphStore, iri

LITERAL_PREFIX = "lit:"
STRUCT_EDGES = {V.kg("contains"): "structure", V.kg("hasChunk"): "structure"}


def kind_of(node: str) -> str:
    if node.startswith(V.RES + "folder/"):
        return "folder"
    if node.startswith(V.RES + "file/"):
        return "file"
    if node.startswith(V.RES + "chunk/"):
        return "chunk"
    if node.startswith(V.RES + "question/"):
        return "question"
    if node.startswith(V.KG):
        return "class"
    return "entity"


def literal_id(stmt: str) -> str:
    return LITERAL_PREFIX + stmt[len(V.RES + "stmt/"):]


def edge_id(source: str, predicate: str, target: str) -> str:
    """Stable edge id shared by every endpoint: sha1(source|predicate|target)[:16]."""
    import hashlib

    return hashlib.sha1(f"{source}|{predicate}|{target}".encode()).hexdigest()[:16]


class ViewBuilder:
    """Accumulates nodes and edges, adding missing endpoint nodes so every edge is drawable."""

    def __init__(self, store: GraphStore, statuses: dict | None = None):
        self.store = store
        self.statuses = statuses if statuses is not None else store.statuses()
        self.nodes: dict[str, dict] = {}
        self.edges: dict[str, dict] = {}
        self._file_status: dict[str, str] = {}

    # ---- status ----------------------------------------------------------
    def file_status(self, fid: str) -> str:
        if fid not in self._file_status:
            self._file_status[fid] = self.statuses.get(V.file_iri(fid), V.LIVE)
        return self._file_status[fid]

    def status_of(self, node: str) -> str:
        k = kind_of(node)
        if k == "chunk":
            return self.file_status(F.chunk_file_id(node))
        return self.statuses.get(node, V.LIVE)

    # ---- nodes -------------------------------------------------------------
    def node(self, node: str, layer: str, graph: str | None = None) -> dict:
        if node in self.nodes:
            return self.nodes[node]
        k = kind_of(node)
        n = {
            "id": node,
            "label": F.label_of(self.store, node) if k != "question" else _question_label(self.store, node),
            "kind": k,
            "layer": layer,
            "status": self.status_of(node),
            "graph": V.graph_short(graph) if graph else _primary_graph(self.store, node),
        }
        if k == "entity":
            t = _type_of(self.store, node)
            if t:
                n["type"] = t
        self.nodes[node] = n
        return n

    def literal_node(self, fact: F.Fact, layer: str) -> dict:
        # one value node per (subject, predicate, value) so ids stay stable across endpoints
        nid = LITERAL_PREFIX + V.short_hash(fact.s, fact.p, F.norm_literal(fact.o.value), n=16)
        if nid not in self.nodes:
            dt = fact.o.datatype.value if fact.o.datatype is not None else None
            self.nodes[nid] = {"id": nid, "label": fact.o.value, "kind": "entity", "type": "Literal",
                               "layer": layer, "status": fact.status, "graph": V.graph_short(fact.graph),
                               "datatype": dt}
        return self.nodes[nid]

    # ---- edges -------------------------------------------------------------
    def edge(self, s: str, p: str, o: str, layer: str, graph: str, status: str | None = None,
             score: float | None = None, endpoint_layer: str | None = None, prefer_live: bool = True) -> dict:
        eid = edge_id(s, p, o)
        if eid in self.edges:
            old = self.edges[eid]
            # the same triple can exist in several graphs (e.g. a stale and a fresh fact): keep the live one
            if prefer_live and old["status"] != V.LIVE and (status or V.LIVE) == V.LIVE:
                del self.edges[eid]
            else:
                return old
        if not o.startswith(LITERAL_PREFIX):
            self.node(o, endpoint_layer or layer)
        self.node(s, endpoint_layer or layer)
        e = {"id": eid, "source": s, "target": o, "predicate": p, "label": V.local_name(p),
             "layer": layer, "status": status or V.LIVE, "graph": V.graph_short(graph)}
        if score is not None:
            e["score"] = score
        self.edges[eid] = e
        return e

    def fact_edge(self, fact: F.Fact, layer: str = "enrichment") -> dict:
        if isinstance(fact.o, ox.NamedNode):
            target = fact.o.value
        else:
            target = self.literal_node(fact, layer)["id"]
        e = self.edge(fact.s, fact.p, target, layer, fact.graph, status=fact.status, endpoint_layer=layer)
        if e["graph"] == V.graph_short(fact.graph):
            e["fact"] = True
            e["statement"] = fact.iri
        return e

    def result(self) -> dict:
        return {"nodes": list(self.nodes.values()), "edges": list(self.edges.values())}


def _type_of(store: GraphStore, node: str) -> str | None:
    for q in store.quads(s=node, p=V.RDF_TYPE):
        if q.object.value.startswith(V.KG):
            return F.label_of(store, q.object.value)
    return None


def _primary_graph(store: GraphStore, node: str) -> str:
    qs = store.quads(s=node, p=V.RDF_TYPE)
    return V.graph_short(qs[0].graph_name.value) if qs else ""


def _question_label(store: GraphStore, node: str) -> str:
    v = store.value(node, V.kg("text"), V.G_QUESTIONS)
    text = v.value if v is not None else V.local_name(node)
    return text if len(text) <= 80 else text[:79] + "…"


# ---- enrichment graph diff ---------------------------------------------------------
def graph_diff(store: GraphStore, run_id: str, vb: ViewBuilder | None = None) -> dict:
    """Nodes and edges one enrichment graph added (used for the `triples` event and review)."""
    vb = vb or ViewBuilder(store)
    g = V.g_enrich(run_id)
    for q in store.quads(p=V.RDF_TYPE, g=g):
        s, o = q.subject.value, q.object.value
        if F.is_entity(s):
            vb.node(s, "enrichment", g)
            if o.startswith(V.KG):
                vb.edge(s, V.RDF_TYPE, o, "classes", g, status=vb.status_of(s), endpoint_layer="classes")
                vb.nodes[s]["layer"] = "enrichment"
        elif o == V.OWL_CLASS:
            vb.node(s, "classes", g)
            for parent in store.values(s, V.RDFS_SUBCLASS, g):
                vb.edge(s, V.RDFS_SUBCLASS, parent.value, "classes", g, status=vb.status_of(s))
    for fact in _facts_in_graph(store, g, vb.statuses):
        vb.fact_edge(fact)
    for q in store.quads(p=V.kg("mentions"), g=g):
        vb.edge(q.subject.value, V.kg("mentions"), q.object.value, "enrichment", g,
                status=vb.status_of(q.object.value))
    for q in store.quads(p=V.kg("hasReceipt"), g=g):
        # receipts added to facts created elsewhere (sync re-checks): show the fact as touched
        fact = F.get_fact(store, q.subject.value)
        if fact and fact.graph != g:
            vb.fact_edge(fact)
    for q in store.quads(p=V.kg("conflictsWith"), g=g):
        for stmt in (q.subject.value, q.object.value):
            fact = F.get_fact(store, stmt)
            if fact:
                vb.fact_edge(fact)
    return vb.result()


def _facts_in_graph(store: GraphStore, g: str, statuses: dict) -> list[F.Fact]:
    out = []
    retired = [q.subject.value for q in store.quads(p=V.kg("originalGraph"), o=iri(g), g=V.G_META)]
    for stmt in retired:  # hidden facts whose statement node moved to the meta graph
        f = F.get_fact(store, stmt)
        if f:
            out.append(f)
    for q in store.quads(p=V.RDF_TYPE, o=iri(V.RDF_STATEMENT), g=g):
        stmt = q.subject.value
        s, p, o = (store.value(stmt, x, g) for x in (V.RDF_SUBJECT, V.RDF_PREDICATE, V.RDF_OBJECT))
        if s is not None and p is not None and o is not None:
            out.append(F.Fact(stmt, s.value, p.value, o, g, statuses.get(stmt, V.LIVE)))
    return out


# ---- whole-graph view -----------------------------------------------------------------
ALL_LAYERS = ("structure", "mentions", "similarity", "enrichment", "classes")


def full_graph(store: GraphStore, include_stale: bool = False, include_questions: bool = False,
               layers: tuple[str, ...] = ALL_LAYERS) -> dict:
    vb = ViewBuilder(store)
    visible = lambda st: include_stale or st in (V.LIVE, V.PENDING)  # noqa: E731

    graphs = store.graphs()
    if "structure" in layers:
        for g in graphs:
            short = V.graph_short(g)
            if not short.startswith("source/"):
                continue
            fid = short.split("/", 1)[1]
            fst = vb.file_status(fid)
            if not visible(fst):
                continue
            for q in store.quads(g=g):
                p = q.predicate.value
                if p in STRUCT_EDGES:
                    vb.edge(q.subject.value, p, q.object.value, "structure", g, status=fst)
        # folders: live if any visible live file below them
        for n in vb.nodes.values():
            if n["kind"] == "folder":
                n["status"] = V.LIVE if _folder_has_live(store, n["id"], vb) else V.REMOVED
    if "mentions" in layers:
        for g in graphs:
            short = V.graph_short(g)
            if not short.startswith("ingest/"):
                continue
            fst = vb.file_status(short.split("/", 1)[1])
            if not visible(fst):
                continue
            for q in store.quads(p=V.kg("mentions"), g=g):
                ent = q.object.value
                st = fst if fst != V.LIVE else vb.status_of(ent)
                if visible(vb.status_of(ent)):
                    vb.edge(q.subject.value, V.kg("mentions"), ent, "mentions", g, status=st)
    if "similarity" in layers:
        for q in store.quads(p=V.RDF_TYPE, o=iri(V.kg("SimilarityLink")), g=V.G_SIMILARITY):
            node = q.subject.value
            st = vb.statuses.get(node, V.LIVE)
            if not visible(st):
                continue
            a = store.value(node, V.kg("linkSource"), V.G_SIMILARITY)
            b = store.value(node, V.kg("linkTarget"), V.G_SIMILARITY)
            score = store.value(node, V.kg("score"), V.G_SIMILARITY)
            if a is None or b is None:
                continue
            if not (visible(vb.status_of(a.value)) and visible(vb.status_of(b.value))):
                continue
            e = vb.edge(a.value, V.kg("possiblyRelatedTo"), b.value, "similarity", V.G_SIMILARITY, status=st,
                        score=float(score.value) if score is not None else None, endpoint_layer="structure")
            e["link"] = node
    if "enrichment" in layers:
        for g in graphs:
            run = V.run_id_of(g)
            if not run:
                continue
            review = store.review_status(run)
            if review == "rejected" and not include_stale:
                continue
            sub = ViewBuilder(store, vb.statuses)
            graph_diff(store, run, sub)
            for nid, n in sub.nodes.items():
                if visible(n["status"]) and nid not in vb.nodes:
                    vb.nodes[nid] = n
            for eid, e in sub.edges.items():
                if not visible(e["status"]) or (e["layer"] == "classes" and "classes" not in layers):
                    continue
                if eid not in vb.edges or (vb.edges[eid]["status"] != V.LIVE and e["status"] == V.LIVE):
                    vb.edges[eid] = e
            kept = {id(e) for e in vb.edges.values()}
            for e in sub.edges.values():  # endpoint nodes of edges we kept
                if id(e) in kept:
                    for end in (e["source"], e["target"]):
                        if end not in vb.nodes and end in sub.nodes:
                            vb.nodes[end] = sub.nodes[end]
    if "classes" in layers:
        # rdf:type edges from every shown entity to its class node
        for n in list(vb.nodes.values()):
            if n["kind"] != "entity" or n.get("type") == "Literal":
                continue
            for q in store.quads(s=n["id"], p=V.RDF_TYPE):
                c = q.object.value
                if c.startswith(V.KG) and visible(vb.status_of(c)):
                    vb.edge(n["id"], V.RDF_TYPE, c, "classes", q.graph_name.value, status=n["status"],
                            endpoint_layer="classes")
        for n in list(vb.nodes.values()):
            if n["kind"] == "class":
                n["layer"] = "classes"
                for q in store.quads(s=n["id"], p=V.RDFS_SUBCLASS):
                    vb.edge(n["id"], V.RDFS_SUBCLASS, q.object.value, "classes", q.graph_name.value,
                            endpoint_layer="classes")
    if include_questions:
        for q in store.quads(p=V.RDF_TYPE, o=iri(V.kg("Question")), g=V.G_QUESTIONS):
            qn = q.subject.value
            vb.node(qn, "questions", V.G_QUESTIONS)
            for used in store.values(qn, V.kg("usedFact"), V.G_QUESTIONS):
                fact = F.get_fact(store, used.value)
                if fact and fact.s in vb.nodes:
                    vb.edge(qn, V.kg("usedFact"), fact.s, "questions", V.G_QUESTIONS)
            for made in store.values(qn, V.kg("createdFact"), V.G_QUESTIONS):
                fact = F.get_fact(store, made.value)
                if fact and fact.s in vb.nodes:
                    vb.edge(qn, V.kg("createdFact"), fact.s, "questions", V.G_QUESTIONS)
    # final filter: hide nodes that are not visible (endpoint nodes may have been added lazily)
    out = vb.result()
    if not include_stale:
        hidden = {n["id"] for n in out["nodes"] if not visible(n["status"])}
        out["nodes"] = [n for n in out["nodes"] if n["id"] not in hidden]
        out["edges"] = [e for e in out["edges"] if e["source"] not in hidden and e["target"] not in hidden]
    return out


def _folder_has_live(store: GraphStore, folder: str, vb: ViewBuilder) -> bool:
    prefix = folder[len(V.RES + "folder/"):]
    if prefix == "root":
        prefix = ""
    for n in vb.nodes.values():
        if n["kind"] == "file" and n["status"] == V.LIVE:
            path = store.value(n["id"], V.kg("path"))
            if path is not None and (not prefix or path.value.startswith(prefix + "/")):
                return True
    return False


# ---- node detail ------------------------------------------------------------------------
def node_detail(store: GraphStore, node: str) -> dict | None:
    vb = ViewBuilder(store)
    if node.startswith(LITERAL_PREFIX):
        fact = F.get_fact(store, V.stmt_iri(node[len(LITERAL_PREFIX):]))
        if not fact:
            return None
        return {"iri": node, "label": fact.o.value, "kind": "entity", "types": ["Literal"], "status": fact.status,
                "aliases": [], "properties": [], "incoming": [vb.fact_edge(fact)], "outgoing": [],
                "mentioned_in": [], "receipts": [r.to_api() for r in F.receipts_of(store, fact.iri)]}
    quads = store.quads(s=node)
    if not quads and not store.quads(o=iri(node)):
        return None
    k = kind_of(node)
    types = sorted({F.label_of(store, q.object.value) for q in quads if q.predicate.value == V.RDF_TYPE})
    aliases = sorted({q.object.value for q in quads if q.predicate.value == V.SKOS_ALT})
    props, outgoing, incoming = [], [], []
    for q in quads:
        p, o, g = q.predicate.value, q.object, q.graph_name.value
        if g == V.G_META and p in (V.kg("status"), V.kg("statusChangedAt")):
            continue
        is_iri = isinstance(o, ox.NamedNode)
        props.append({
            "predicate": p, "label": V.local_name(p), "value": o.value, "is_iri": is_iri,
            "graph": V.graph_short(g), "status": _triple_status(store, vb, node, p, o, g),
        })
        if is_iri and p not in (V.RDF_TYPE,) and not o.value.startswith(V.KG) and g != V.G_META:
            outgoing.append(_edge_for(store, vb, node, p, o, g))
    for q in store.quads(o=iri(node)):
        p, g = q.predicate.value, q.graph_name.value
        if g == V.G_META or p in (V.RDF_SUBJECT, V.RDF_OBJECT, V.kg("linkSource"), V.kg("linkTarget"), V.kg("fromChunk"), V.kg("fromFile")):
            continue
        incoming.append(_edge_for(store, vb, q.subject.value, p, q.object, g))
    # facts about this entity (including literal-valued ones) as edges
    for fact in F.facts_about(store, node, statuses_ok=tuple(V.ALL_STATUSES)):
        e = vb.fact_edge(fact)
        if e["id"] not in {x["id"] for x in outgoing}:
            outgoing = [x for x in outgoing if not (x["predicate"] == fact.p and x["target"] == e["target"])] + [e]
    mentioned = []
    if k == "entity":
        for q in store.quads(p=V.kg("mentions"), o=iri(node)):
            chunk = q.subject.value
            mentioned.append({"chunk": chunk, "file": V.file_iri(F.chunk_file_id(chunk)),
                              "graph": V.graph_short(q.graph_name.value), "status": vb.status_of(chunk)})
    receipts = []
    for fact in F.facts_about(store, node, statuses_ok=tuple(V.ALL_STATUSES)):
        for r in F.receipts_of(store, fact.iri):
            d = r.to_api()
            d["predicate"] = fact.p
            d["value"] = fact.o.value
            d["conflicts_with"] = F.conflicts_of(store, fact.iri)
            receipts.append(d)
    out = {
        "iri": node,
        "label": vb.node(node, "structure")["label"],
        "kind": k,
        "types": types,
        "status": vb.status_of(node),
        "aliases": aliases,
        "properties": props,
        "incoming": incoming,
        "outgoing": outgoing,
        "mentioned_in": _dedupe(mentioned),
        "receipts": receipts,
    }
    if k == "chunk":
        text = store.value(node, V.kg("content"))
        out["text"] = text.value if text is not None else ""
    if k == "file":
        out["chunks"] = [q.object.value for q in quads if q.predicate.value == V.kg("hasChunk")]
    return out


def _dedupe(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for i in items:
        key = (i["chunk"], i["graph"])
        if key not in seen:
            seen.add(key)
            out.append(i)
    return out


def _layer_for(p: str, g: str) -> str:
    short = V.graph_short(g)
    if p in STRUCT_EDGES or p == V.kg("inFolder"):
        return "structure"
    if p in (V.RDF_TYPE, V.RDFS_SUBCLASS):
        return "classes"
    if p == V.kg("possiblyRelatedTo"):
        return "similarity"
    if short.startswith("ingest/"):
        return "mentions"
    if short == "questions":
        return "questions"
    return "enrichment"


def _triple_status(store, vb, s, p, o, g) -> str:
    short = V.graph_short(g)
    if short.startswith(("source/", "ingest/")):
        return vb.file_status(short.split("/", 1)[1])
    if short.startswith("enrich/"):
        run = short.split("/", 1)[1]
        return {"accepted": V.LIVE, "pending": V.PENDING, "rejected": V.REJECTED}.get(store.review_status(run), V.LIVE)
    return V.LIVE


def _edge_for(store, vb, s, p, o, g) -> dict:
    status = _triple_status(store, vb, s, p, o, g)
    target = o.value
    eid = edge_id(s, p, target)
    e = {"id": eid, "source": s, "target": target, "predicate": p, "label": V.local_name(p),
         "layer": _layer_for(p, g), "status": status, "graph": V.graph_short(g)}
    return e
