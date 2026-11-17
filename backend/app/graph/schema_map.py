"""Class-level schema map: which properties link which classes, over LIVE facts only.

A row is (subject class, property, object class | "value", count): "Contract --forProject-->
Project (2)" means two live facts link a Contract to a Project with kg:forProject. Entities
with several classes count under each; untyped entities count as "Thing". Types are read from
live data graphs only (a pending run's types only for that run), and a generic class (Entity,
Concept, Thing) counts only when the entity has no specific class.

The map is built by one aggregating SPARQL query and cached per store, keyed on the store's
change counter (`GraphStore.version`) and the pending runs a question may read, so it rebuilds
lazily after any write.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Iterable

import pyoxigraph as ox

from . import vocab as V
from .store import GraphStore

THING = "Thing"
VALUE = "value"
_CACHE_ATTR = "_schema_map_cache"


@dataclass(frozen=True)
class MapRow:
    s_class: str  # class IRI or "Thing"
    p: str  # property IRI
    o_class: str  # class IRI, "Thing", or "value" for literals
    count: int

    def line(self, with_count: bool = True) -> str:
        out = f"{class_name(self.s_class)} --{V.local_name(self.p)}--> {class_name(self.o_class)}"
        return out + (f" ({self.count})" if with_count else "")

    def to_api(self) -> dict:
        return {"subject_class": self.s_class, "property": self.p, "object_class": self.o_class,
                "count": self.count, "line": self.line()}


def class_name(c: str) -> str:
    return c if c in (THING, VALUE) else V.local_name(c)


def norm_class(c: str) -> str:
    """Accept a class IRI, a kg: short name or a bare local name ("Contract")."""
    if c in (THING, VALUE) or c.startswith("http"):
        return c
    if c.startswith("kg:"):
        c = c[3:]
    return V.kg(c)


def _generic() -> frozenset[str]:
    from .ontology import GENERIC_CLASSES

    return GENERIC_CLASSES


def _live_graph_set(store: GraphStore, runs: tuple[str, ...]) -> set[str]:
    """live_data_graphs as a set, cached per store version (classes_of is called per entity)."""
    cache = getattr(store, "_live_graph_cache", None)
    key = (store.version, tuple(sorted(runs)))
    if cache is None or cache[0] != key:
        cache = (key, set(store.live_data_graphs(runs)))
        store._live_graph_cache = cache
    return cache[1]


def classes_of(store: GraphStore, entity: str, runs: Iterable[str] = ()) -> list[str]:
    """The kg: classes an entity is typed with in live data graphs (a pending run's types only when
    the run is in `runs`). Specific classes win: generic ones (Entity, Concept, Thing) are kept only
    when there is no specific type. ["Thing"] when untyped."""
    live = _live_graph_set(store, tuple(runs))
    found = {q.object.value for q in store.quads(s=entity, p=V.RDF_TYPE)
             if isinstance(q.object, ox.NamedNode) and q.object.value.startswith(V.KG)
             and q.graph_name.value in live}
    specific = {c for c in found if c not in _generic()}
    return sorted(specific or found) or [THING]


# ---- building ----------------------------------------------------------------------
def _build(store: GraphStore, runs: tuple[str, ...]) -> list[MapRow]:
    graphs = store.live_data_graphs(runs)
    # Statement status lives in the meta graph: it is a named graph here but not part of the
    # default graph, so class lookups (default graph) only see live data graphs.
    named = [ox.NamedNode(g) for g in graphs] + [ox.NamedNode(V.G_META)]
    values_g = " ".join(f"<{g}>" for g in graphs)
    generic = ", ".join(f"<{c}>" for c in sorted(_generic()))
    q = V.SPARQL_PREFIXES + f"""
SELECT ?sc ?p ?oc (COUNT(DISTINCT ?st) AS ?n) WHERE {{
  VALUES ?g {{ {values_g} }}
  GRAPH ?g {{ ?st a rdf:Statement ; rdf:subject ?s ; rdf:predicate ?p ; rdf:object ?o }}
  OPTIONAL {{ GRAPH <{V.G_META}> {{ ?st kg:status ?stat }} }}
  FILTER(!BOUND(?stat) || ?stat = "{V.LIVE}" || ?stat = "{V.PENDING}")
  OPTIONAL {{ ?s a ?sc0 . FILTER(STRSTARTS(STR(?sc0), "{V.KG}"))
             FILTER(?sc0 NOT IN ({generic}) || NOT EXISTS {{ ?s a ?sx . FILTER(STRSTARTS(STR(?sx), "{V.KG}") && ?sx NOT IN ({generic})) }}) }}
  OPTIONAL {{ ?o a ?oc0 . FILTER(STRSTARTS(STR(?oc0), "{V.KG}"))
             FILTER(?oc0 NOT IN ({generic}) || NOT EXISTS {{ ?o a ?ox . FILTER(STRSTARTS(STR(?ox), "{V.KG}") && ?ox NOT IN ({generic})) }}) }}
  BIND(COALESCE(STR(?sc0), "{THING}") AS ?sc)
  BIND(IF(isLiteral(?o), "{VALUE}", COALESCE(STR(?oc0), "{THING}")) AS ?oc)
}} GROUP BY ?sc ?p ?oc"""
    # (A pending statement can only be in the dataset when its run is in `runs`: other pending
    # enrichment graphs are not live data graphs.)
    if not graphs:
        return []
    res = store.raw_query(q, default_graph=[ox.NamedNode(g) for g in graphs], named_graphs=named)
    rows = [MapRow(r["sc"].value, r["p"].value, r["oc"].value, int(r["n"].value)) for r in res]
    return sorted(rows, key=lambda r: (-r.count, r.line()))


def get_map(store: GraphStore, runs: Iterable[str] = ()) -> list[MapRow]:
    """The schema map rows, rebuilt only when the store changed since the last build."""
    key_runs = tuple(sorted(set(runs)))
    with store.lock:
        cache = getattr(store, _CACHE_ATTR, None)
        if cache is None:
            cache = {}
            setattr(store, _CACHE_ATTR, cache)
        version = store.version
        hit = cache.get(key_runs)
        if hit is not None and hit[0] == version:
            return hit[1]
        rows = _build(store, key_runs)
        if len(cache) > 16:  # one entry per set of pending runs; keep it small
            cache.clear()
        cache[key_runs] = (version, rows)
        return rows


# ---- reachable section ---------------------------------------------------------------------
_CAMEL = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")


def _tokens(text: str) -> set[str]:
    from ..llm.heuristics import content_tokens  # local import: graph must not depend on llm at import

    spaced = " ".join(_CAMEL.findall(text)) if text else ""
    return set(content_tokens(spaced + " " + (text or "")))


def _row_tokens(r: MapRow) -> set[str]:
    return _tokens(V.local_name(r.p)) | _tokens(class_name(r.s_class)) | _tokens(class_name(r.o_class))


def reachable_rows(store: GraphStore, start_classes: Iterable[str], question_terms=None, limit: int = 60,
                   runs: Iterable[str] = ()) -> list[MapRow]:
    """Map rows reachable from the start classes, following rows in BOTH directions, any depth.

    BFS over classes with a visited set. When more rows than `limit` are reachable, the rows
    nearest the start come first, then those whose property/class names best match the question;
    a kept row also keeps the rows that connect it back to the start (so a route is never cut).
    """
    rows = get_map(store, runs)
    starts = [norm_class(c) for c in start_classes]
    if not rows or not starts:
        return []
    by_class: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_class.setdefault(r.s_class, []).append(i)
        if r.o_class != VALUE and r.o_class != r.s_class:
            by_class.setdefault(r.o_class, []).append(i)
    dist: dict[str, int] = {}
    parent: dict[str, int | None] = {}
    row_dist: dict[int, int] = {}
    queue = deque()
    for c in starts:
        if c not in dist:
            dist[c], parent[c] = 0, None
            queue.append(c)
    while queue:
        c = queue.popleft()
        for i in by_class.get(c, []):
            if i in row_dist:
                continue
            row_dist[i] = dist[c]
            r = rows[i]
            for other in (r.s_class, r.o_class):
                if other != VALUE and other not in dist:
                    dist[other], parent[other] = dist[c] + 1, i
                    queue.append(other)
    reached = list(row_dist)
    if len(reached) <= limit:
        return [rows[i] for i in sorted(reached, key=lambda i: (row_dist[i], -rows[i].count, rows[i].line()))]

    if isinstance(question_terms, str):
        q_tokens = _tokens(question_terms)
    else:
        q_tokens = set().union(*(_tokens(t) for t in question_terms or [])) if question_terms else set()

    def match(i: int) -> int:
        return len(q_tokens & _row_tokens(rows[i]))

    def chain(i: int) -> list[int]:
        """Rows linking row i back to a start class (nearest endpoint's discovery rows)."""
        out, r = [], rows[i]
        near = min((c for c in (r.s_class, r.o_class) if c in dist), key=lambda c: dist[c])
        p = parent.get(near)
        while p is not None and p not in out:
            out.append(p)
            pr = rows[p]
            near = min((c for c in (pr.s_class, pr.o_class) if c in dist), key=lambda c: dist[c])
            p = parent.get(near)
        return list(reversed(out))

    nearest = sorted((i for i in reached if row_dist[i] == 0), key=lambda i: (-match(i), -rows[i].count))
    further = sorted((i for i in reached if row_dist[i] > 0), key=lambda i: (-match(i), row_dist[i], -rows[i].count))
    picked: list[int] = []
    for i in nearest + further:
        if len(picked) >= limit:
            break
        for j in chain(i) + [i]:
            if j not in picked:
                picked.append(j)
    picked = picked[:max(limit, 1)]
    return [rows[i] for i in sorted(picked, key=lambda i: (row_dist[i], -match(i), -rows[i].count))]


def reachable_section(store: GraphStore, start_classes: Iterable[str], question_terms=None, limit: int = 60,
                      runs: Iterable[str] = ()) -> list[str]:
    """Readable lines ("Contract --forProject--> Project (2)") of the reachable map section."""
    return [r.line() for r in reachable_rows(store, start_classes, question_terms, limit, runs)]
