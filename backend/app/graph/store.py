"""GraphStore: a thin wrapper over pyoxigraph with named-graph and status helpers.

Status model
------------
Every status (files, entities, facts, receipts, terms, similarity links) is stored in
the meta graph as ``<item> kg:status "live"`` plus ``kg:statusChangedAt``. Items without
a status triple are live.

A fact that stops being live is *retracted*: its asserted triple is removed from its
data graph, while its rdf:Statement node (subject/predicate/object, receipts) stays as
the historical record. Similarity links follow the same pattern. Chat queries therefore
only need graph-level filtering (FROM clauses), which the backend adds.
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import pyoxigraph as ox

from . import vocab as V

Term = ox.NamedNode | ox.Literal | ox.BlankNode


def iri(value: str) -> ox.NamedNode:
    return ox.NamedNode(value)


def lit(value, datatype: str | None = None) -> ox.Literal:
    if isinstance(value, bool):
        return ox.Literal(str(value).lower(), datatype=ox.NamedNode(V.XSD + "boolean"))
    if isinstance(value, int):
        return ox.Literal(str(value), datatype=ox.NamedNode(V.XSD + "integer"))
    if isinstance(value, float):
        return ox.Literal(repr(value), datatype=ox.NamedNode(V.XSD + "double"))
    if datatype:
        return ox.Literal(str(value), datatype=ox.NamedNode(datatype))
    return ox.Literal(str(value))


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def term_value(t) -> str | None:
    if t is None:
        return None
    return t.value


def term_to_json(t) -> dict | None:
    if t is None:
        return None
    if isinstance(t, ox.NamedNode):
        return {"type": "uri", "value": t.value}
    if isinstance(t, ox.Literal):
        out = {"type": "literal", "value": t.value}
        if t.datatype and t.datatype.value != V.XSD + "string":
            out["datatype"] = t.datatype.value
        return out
    return {"type": "bnode", "value": str(t)}


class GraphStore:
    def __init__(self, path: Path | None = None):
        if path is None:
            self._store = ox.Store()
        else:
            Path(path).mkdir(parents=True, exist_ok=True)
            self._store = ox.Store(str(path))
        self.lock = threading.RLock()
        self._version = 0  # bumped by every write path (see `version`)

    # ---- change counter ----------------------------------------------------
    @property
    def version(self) -> int:
        """A counter that moves on every write; caches (e.g. the schema map) key on it."""
        return self._version

    def _bump(self) -> None:
        with self.lock:
            self._version += 1

    # ---- raw access ----------------------------------------------------
    @property
    def raw(self) -> ox.Store:
        # Raw access is only used for writes (facts.set_fact_status); count it as one.
        self._bump()
        return self._store

    def add(self, s: str, p: str, o: Term, g: str) -> None:
        self._store.add(ox.Quad(iri(s), iri(p), o, iri(g)))
        self._bump()

    def add_many(self, quads: Iterable[tuple[str, str, Term, str]]) -> None:
        self._store.extend(ox.Quad(iri(s), iri(p), o, iri(g)) for s, p, o, g in quads)
        self._bump()

    def quads(self, s: str | None = None, p: str | None = None, o: Term | None = None, g: str | None = None):
        return list(
            self._store.quads_for_pattern(
                iri(s) if s else None, iri(p) if p else None, o, iri(g) if g else None
            )
        )

    def remove_pattern(self, s=None, p=None, o=None, g=None) -> int:
        qs = self.quads(s, p, o, g)
        for q in qs:
            self._store.remove(q)
        if qs:
            self._bump()
        return len(qs)

    def remove_quad(self, q: ox.Quad) -> None:
        self._store.remove(q)
        self._bump()

    def clear_graph(self, g: str) -> None:
        node = iri(g)
        if node in set(self._store.named_graphs()):
            self._store.clear_graph(node)
            self._bump()

    def drop_graph(self, g: str) -> None:
        node = iri(g)
        if node in set(self._store.named_graphs()):
            self._store.remove_graph(node)
            self._bump()

    def graphs(self) -> list[str]:
        return [n.value for n in self._store.named_graphs()]

    def value(self, s: str, p: str, g: str | None = None):
        for q in self._store.quads_for_pattern(iri(s), iri(p), None, iri(g) if g else None):
            return q.object
        return None

    def values(self, s: str, p: str, g: str | None = None) -> list:
        return [q.object for q in self._store.quads_for_pattern(iri(s), iri(p), None, iri(g) if g else None)]

    def set_value(self, s: str, p: str, o: Term, g: str) -> None:
        self.remove_pattern(s, p, None, g)
        self.add(s, p, o, g)

    def __len__(self) -> int:
        return len(self._store)

    # ---- SPARQL --------------------------------------------------------
    def select(self, sparql: str, *, union: bool = True, graphs: list[str] | None = None) -> list[dict]:
        """Run a SELECT and return rows as {var: Term}."""
        res = self._run(sparql, union=union, graphs=graphs)
        if isinstance(res, bool):
            raise ValueError("expected a SELECT query")
        return _rows(res)

    def run_query(self, sparql: str, *, union: bool = True, graphs: list[str] | None = None):
        """Run SELECT/ASK/CONSTRUCT. Returns ('select', vars, rows) | ('boolean', bool) | ('triples', list)."""
        res = self._run(sparql, union=union, graphs=graphs)
        if isinstance(res, bool) or isinstance(res, ox.QueryBoolean):
            return ("boolean", bool(res))
        if isinstance(res, ox.QuerySolutions):
            variables = [v.value for v in res.variables]
            rows = []
            for sol in res:
                rows.append({v: sol[v] for v in variables})
            return ("select", variables, rows)
        return ("triples", list(res))

    def _run(self, sparql: str, *, union: bool, graphs: list[str] | None):
        q = sparql if "PREFIX kg:" in sparql else V.SPARQL_PREFIXES + sparql
        if graphs is not None:
            nodes = [iri(g) for g in graphs] or [ox.DefaultGraph()]
            return self._store.query(q, default_graph=nodes, named_graphs=[iri(g) for g in graphs])
        return self._store.query(q, use_default_graph_as_union=union)

    def raw_query(self, sparql: str, *, default_graph: list, named_graphs: list):
        """Read-only query with an explicit dataset (does not count as a write)."""
        return self._store.query(sparql, default_graph=default_graph or [ox.DefaultGraph()],
                                 named_graphs=named_graphs)

    def update(self, sparql: str) -> None:
        q = sparql if "PREFIX kg:" in sparql else V.SPARQL_PREFIXES + sparql
        self._store.update(q)
        self._bump()

    # ---- status (meta graph) -------------------------------------------
    def status(self, item: str) -> str:
        v = self.value(item, V.kg("status"), V.G_META)
        return v.value if v is not None else V.LIVE

    def set_status(self, item: str, status: str, when: str | None = None) -> None:
        if self.status(item) == status and self.value(item, V.kg("status"), V.G_META) is not None:
            return
        self.set_value(item, V.kg("status"), lit(status), V.G_META)
        self.set_value(item, V.kg("statusChangedAt"), lit(when or now_iso(), V.XSD + "dateTime"), V.G_META)

    def statuses(self) -> dict[str, str]:
        return {
            q.subject.value: q.object.value
            for q in self._store.quads_for_pattern(None, iri(V.kg("status")), None, iri(V.G_META))
        }

    def status_changed_at(self, item: str) -> str | None:
        v = self.value(item, V.kg("statusChangedAt"), V.G_META)
        return v.value if v is not None else None

    def is_live(self, item: str) -> bool:
        return self.status(item) == V.LIVE

    # ---- live-only filtering --------------------------------------------
    def live_data_graphs(self, include_runs: Iterable[str] = ()) -> list[str]:
        """Graphs chat queries may read: never questions or meta, never hidden items.

        - ontology and similarity
        - source/<f> and ingest/<f> of live files
        - enrich/<run> whose review status is accepted (plus `include_runs`, e.g. the
          pending graph created by the question being answered)
        """
        include = set(include_runs)
        statuses = self.statuses()
        out = [V.G_ONTOLOGY, V.G_SIMILARITY]
        for g in self.graphs():
            short = V.graph_short(g)
            if short.startswith("source/") or short.startswith("ingest/"):
                fid = short.split("/", 1)[1]
                if statuses.get(V.file_iri(fid), V.LIVE) == V.LIVE:
                    out.append(g)
            elif short.startswith("enrich/"):
                run = short.split("/", 1)[1]
                review = self.review_status(run)
                if review == "accepted" or run in include:
                    out.append(g)
        return out

    def review_status(self, run_id: str) -> str:
        v = self.value(V.g_enrich(run_id), V.kg("reviewStatus"), V.G_META)
        return v.value if v is not None else "accepted"

    def live_query(self, sparql: str, include_runs: Iterable[str] = ()):
        """Execute a chat query over live data graphs only.

        Any FROM / FROM NAMED the query carries is stripped; the backend inserts its own
        FROM clauses and also constrains the dataset at the engine level.
        """
        graphs = self.live_data_graphs(include_runs)
        q = add_from_clauses(sparql, graphs)
        return q, self.run_query(q, graphs=graphs)

    # ---- export ---------------------------------------------------------
    def dump_trig(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        prefixes = dict(V.PREFIXES)
        prefixes["g"] = V.GRAPH
        self._store.dump(str(path), format=ox.RdfFormat.TRIG, prefixes=prefixes)


_FROM_RE = re.compile(r"\bFROM\s+(NAMED\s+)?<[^>]*>", re.IGNORECASE)
_UPDATE_RE = re.compile(r"(?<![?$\w])(INSERT|DELETE|LOAD|CLEAR|DROP|CREATE|ADD|MOVE|COPY)\b\s", re.IGNORECASE)
_FORBIDDEN_RE = re.compile(r"(?<![?$\w])SERVICE\b", re.IGNORECASE)


def strip_prefixes(query: str) -> tuple[str, str]:
    """Split leading PREFIX/BASE declarations from the query body."""
    pattern = re.compile(r"^\s*((?:PREFIX\s+[^:\s]*:\s*<[^>]*>\s*|BASE\s+<[^>]*>\s*)*)", re.IGNORECASE)
    m = pattern.match(query)
    head = m.group(1) if m else ""
    return head, query[len(m.group(0)) if m else 0:]


def add_from_clauses(query: str, graphs: list[str]) -> str:
    """Strip FROM clauses from `query` and insert ours before the first WHERE / '{'."""
    if _UPDATE_RE.search(_mask_literals(query)):
        raise ValueError("Only read-only queries are allowed")
    if _FORBIDDEN_RE.search(_mask_literals(query)):
        raise ValueError("SERVICE is not allowed")
    head, body = strip_prefixes(query)
    body = _FROM_RE.sub("", body)
    froms = "".join(f"FROM <{g}>\n" for g in graphs)
    masked = _mask_literals(body)
    m = re.search(r"\bWHERE\b", masked, re.IGNORECASE)
    pos = m.start() if m else masked.find("{")
    if pos < 0:
        raise ValueError("Query has no WHERE clause")
    return head + body[:pos] + "\n" + froms + body[pos:]


def _mask_literals(q: str) -> str:
    """Replace string literals and IRIs with same-length blanks (so keyword search is safe)."""
    return re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|<[^>\s]*>', lambda m: " " * len(m.group(0)), q)


def _rows(solutions) -> list[dict]:
    variables = [v.value for v in solutions.variables]
    return [{v: sol[v] for v in variables} for sol in solutions]
