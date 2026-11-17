"""Query agent: graph first, embeddings last. Yields SSE event dicts.

record -> try_graph (query terms, match, describe, SPARQL) -> [retrieve -> extract ->
resolve -> insert -> SPARQL (+1 retry with the inserted triples)] -> answer.
The answer is built only from SPARQL rows over live data graphs and their receipts.
"""
from __future__ import annotations

import re
from typing import Iterator

import pyoxigraph as ox

from ..graph import facts as F
from ..graph import review
from ..graph import vocab as V
from ..graph.store import _mask_literals, strip_prefixes
from ..graph.ontology import live_classes
from ..graph.schema_map import class_name, classes_of, reachable_section
from ..graph.views import ViewBuilder, graph_diff
from ..llm import tasks
from ..state import AppContext
from .describe import describe, neighbourhood
from .extraction import Extractor, retrieve
from .questions import record_question, set_outcome

NO_DATA_TEXT = "Your files don't contain this information."
EXPLORE_ROUNDS = 1  # extra LLM round when a planned query ran and found nothing (cost limit, not depth)
EXPLORE_FRONTIER = 50  # entities whose neighbours one round looks at


def step(stage: str, message: str) -> dict:
    return {"type": "step", "stage": stage, "message": message}


_AGGREGATE_RE = re.compile(r"\b(COUNT|SUM|AVG|MIN|MAX)\s*\(", re.IGNORECASE)
_NUM = r"(?<![\w:.])\d+(?:\.\d+)?"
_ARITH_RE = re.compile(rf"(\?\w+|{_NUM}|\))\s*[*/+]\s*(\?\w+|{_NUM}|\()|(\?\w+|\))\s+-\s+(\?\w+|{_NUM}|\()")


def computes_values(sparql: str) -> str:
    """Strict rule: an answer uses values stated in the files, never ones the query works out.
    Returns what was found (aggregate / arithmetic) or "" when the query only reads values."""
    masked = _mask_literals(sparql)
    body = re.sub(r"<[^<>\s]*>", " ", masked)  # IRIs may contain '-', '/' and digits
    m = _AGGREGATE_RE.search(body)
    if m:
        return f"{m.group(1).upper()}()"
    m = _ARITH_RE.search(body)
    if m:
        return "arithmetic"
    return ""


def not_found(reason: str = "") -> dict:
    """The single "not in your files" answer every strict check ends in."""
    return {"type": "answer", "status": "no_data", "text": NO_DATA_TEXT, "reason": reason,
            "rows": [], "sources": [], "used_facts": []}


_RES_TOKEN = re.compile(r"(?<![\w:<])res:([A-Za-z0-9_\-./%]*[A-Za-z0-9_\-%])")


def _iris_in(obj) -> set[str]:
    """Every resource IRI string found anywhere in a nested payload."""
    if isinstance(obj, str):
        return {obj} if obj.startswith(V.RES) else set()
    if isinstance(obj, dict):
        return set().union(*(_iris_in(v) for v in obj.values())) if obj else set()
    if isinstance(obj, (list, tuple)):
        return set().union(*(_iris_in(v) for v in obj)) if obj else set()
    return set()


def expand_res_names(query: str, known: set[str]) -> str:
    """Rewrite `res:` short names into full <IRIs>.

    Models often write `res:ent/x` (not valid SPARQL: a prefixed name cannot hold '/')
    or drop the path (`res:x` for res:ent/x). A short name without '/' maps to the one
    known IRI that ends with '/x'; anything else is expanded literally.
    """
    masked = _mask_literals(query)
    out = query
    for m in reversed(list(_RES_TOKEN.finditer(masked))):
        local = m.group(1)
        full = V.RES + local
        if full not in known and "/" not in local:
            hits = [k for k in known if k.endswith("/" + local)]
            if len(hits) == 1:
                full = hits[0]
        out = out[: m.start()] + f"<{full}>" + out[m.end():]
    return out


_CLASS = r"(?:kg:[A-Za-z_][\w\-]*|<[^<>\s]+>)"
_TYPE = r"(?:\ba\b|rdf:type|<http://www\.w3\.org/1999/02/22-rdf-syntax-ns#type>)"


def drop_class_filters(query: str) -> str | None:
    """Remove `?x a kg:Class` patterns whose variable is still constrained by something else.

    Classes can be inconsistent (the same kind of thing typed Contract or Agreement), so a class
    filter on a variable a property already constrains can only lose answers. Returns the relaxed
    query, or None when nothing could be dropped safely.
    """
    head, body = strip_prefixes(query)
    removed: set[str] = set()

    def drop(m):
        removed.add(m.group(1))
        return m.group(1) + " " if m.group(0).rstrip().endswith(";") else ""

    out = re.sub(rf"(\?\w+)\s+{_TYPE}\s+{_CLASS}\s*;", drop, body)
    out = re.sub(rf"(\?\w+)\s+{_TYPE}\s+{_CLASS}\s*(?:\.|(?=\s*\}}))", drop, out)

    def drop_tail(m):  # "?x kg:p ?y ; a kg:C ." -> "?x kg:p ?y ."
        subj = re.match(r"\s*(\?\w+)", re.split(r"[.{]", out[:m.start()])[-1])
        if not subj:
            return m.group(0)  # subject is not a variable: leave it
        removed.add(subj.group(1))
        return ""

    out = re.sub(rf";\s*{_TYPE}\s+{_CLASS}(?=\s*[.;}}])", drop_tail, out)
    if not removed or out == body:
        return None
    where = out[out.find("{"):] if "{" in out else out
    if any(not re.search(re.escape(v) + r"\b", where) for v in removed):
        return None  # a variable only the class pattern constrained: keep the original
    return head + out


class QueryAgent:
    def __init__(self, ctx: AppContext, question: str):
        self.ctx = ctx
        self.store = ctx.store
        self.question = question.strip()
        self.runs: tuple[str, ...] = ()
        self.matched_entities: list[dict] = []
        self.matched_classes: list[dict] = []
        self.gate_reason = ""
        self.is_list = False
        self.graph_hit: tuple[str, list[dict]] | None = None  # (query, rows) the graph gave a list question
        self.last_route = ""  # route the last write_sparql planned
        self.relaxed = False  # a class filter was dropped to get rows
        self.explored: tuple[str | None, list[dict]] = (None, [])

    # ---- helpers ---------------------------------------------------------------------
    def _start_classes(self) -> list[str]:
        """Classes of the matched entities (all their types) + the classes matched from type words."""
        out: list[str] = []
        for e in self.matched_entities:
            out += classes_of(self.store, e["iri"], self.runs)
        out += [c["iri"] for c in self.matched_classes]
        return list(dict.fromkeys(out))

    def _schema_section(self) -> tuple[list[str], list[str]]:
        """(start classes, reachable schema-map lines). The map rebuilds itself after any write."""
        start = self._start_classes()
        return start, reachable_section(self.store, start, self.question, runs=self.runs)

    def _sparql(self, description, inserted=None) -> tuple[str | None, list[dict], list[str], str]:
        """Plan a route, get one SPARQL from the LLM and run it over live graphs.

        Returns (query, rows, vars, note); the planned route is left in self.last_route."""
        start, section = self._schema_section()
        out = tasks.write_sparql(self.ctx.llm, self.question, self.matched_entities, self.matched_classes,
                                 description, inserted, schema_map=section,
                                 start_classes=[class_name(c) for c in start])
        self.last_route = out.get("route") or ""
        if not out["sparql"]:
            return None, [], [], out["reason"] or "no matching terms"
        known = _iris_in([self.matched_entities, self.matched_classes, description, inserted or []])
        return self._execute(out["sparql"], known)

    def _execute(self, sparql: str, known: set[str]) -> tuple[str | None, list[dict], list[str], str]:
        """Run an LLM-written query over live graphs (backend FROM clauses, read-only). If it finds
        nothing and filters by class, run it once more without the class filters."""
        sparql = expand_res_names(sparql, known)
        executed, rows, variables, note = self._run_select(sparql)
        if not rows and not note.startswith("only"):
            relaxed = drop_class_filters(sparql)
            if relaxed:
                ex2, rows2, vars2, note2 = self._run_select(relaxed)
                if rows2:
                    self.relaxed = True
                    return ex2, rows2, vars2, note2
        return executed, rows, variables, note

    def _run_select(self, sparql: str) -> tuple[str | None, list[dict], list[str], str]:
        calc = computes_values(sparql)
        if calc:
            return sparql, [], [], f"query rejected: it computes values ({calc}); answers use stated values only"
        try:
            executed, res = self.store.live_query(sparql, include_runs=self.runs)
        except (ValueError, SyntaxError, OSError, RuntimeError) as e:
            return sparql, [], [], f"query failed: {e}"
        if res[0] == "boolean":
            return executed, [{"boolean": res[1]}] if res[1] else [], ["boolean"], ""
        if res[0] != "select":
            return executed, [], [], "only SELECT/ASK queries are used for answers"
        _, variables, rows = res
        clean = [{k: v for k, v in r.items() if v is not None} for r in rows]
        return executed, [r for r in clean if r], variables, ""

    def _explore(self, tried: list[dict]) -> Iterator[dict]:
        """The planned query found nothing: show the LLM the real neighbours (grouped by property, with
        counts) around the anchors and the dead end, and let it write a new query or look further.
        At most EXPLORE_ROUNDS rounds (a cost limit, not a depth rule). Sets self.explored = (query, rows)."""
        self.explored = (None, [])
        frontier = [e["iri"] for e in self.matched_entities]
        for t in tried:  # entities fixed in the failed query are where the route got stuck
            frontier += [x for x in re.findall(r"<([^<>\s]+)>", t.get("sparql") or "") if F.is_entity(x)]
        if not frontier and self.matched_classes:
            for c in self.matched_classes:
                frontier += [q.subject.value for q in self.store.quads(p=V.RDF_TYPE, o=ox.NamedNode(c["iri"]))
                             if F.is_entity(q.subject.value)][:EXPLORE_FRONTIER]
        frontier = [x for x in dict.fromkeys(frontier) if self.store.is_live(x)][:EXPLORE_FRONTIER]
        visited: set[str] = set()
        _, section = self._schema_section()
        for n in range(1, EXPLORE_ROUNDS + 1):
            if not frontier:
                return
            groups, members = neighbourhood(self.store, frontier, self.runs, visited | set(frontier))
            visited |= set(frontier)
            # Also show the next level (the neighbours' own links), so one LLM round can see a longer route.
            nxt_level = list(dict.fromkeys(m for ms in members.values() for m in ms if m not in visited))[:EXPLORE_FRONTIER]
            if nxt_level:
                g2, m2 = neighbourhood(self.store, nxt_level, self.runs, visited | set(nxt_level))
                for g in g2:
                    old = g["id"]
                    g["id"] = "n2-" + old
                    members[g["id"]] = m2.get(old, [])
                groups = groups + g2
                visited |= set(nxt_level)
            if not groups:
                yield step("describe", f"Exploring (round {n}): nothing is linked to "
                                       + ", ".join(F.label_of(self.store, x) for x in frontier[:5]))
                return
            yield step("describe", f"Exploring (round {n}): {len(groups)} neighbour group(s): "
                                   + "; ".join(g["line"] for g in groups[:8]) + ("…" if len(groups) > 8 else ""))
            out = tasks.explore_route(self.ctx.llm, self.question, self.matched_entities, tried, groups, section,
                                      n, EXPLORE_ROUNDS - n)
            if out["sparql"]:
                known = _iris_in([self.matched_entities, groups, frontier]) | set().union(*members.values()) \
                    if members else _iris_in([self.matched_entities, groups, frontier])
                query, rows, _, note = self._execute(out["sparql"], known)
                route = out.get("route") or "(no route given)"
                yield {"type": "sparql", "query": query}
                yield step("sparql", f"Explored route: {route} -> " + (f"{len(rows)} row(s)" if rows else (note or "no rows")))
                tried.append({"route": route, "sparql": query, "result": f"{len(rows)} rows" if rows else (note or "no rows")})
                if rows:
                    self.explored = (query, rows)
                    return
            nxt = [m for gid in out["expand"] for m in members.get(gid, []) if m not in visited]
            if not nxt:
                if not out["sparql"]:
                    yield step("sparql", f"Exploration stopped: {out['reason'] or 'no route found'}")
                return
            frontier = list(dict.fromkeys(nxt))[:EXPLORE_FRONTIER]
            yield step("describe", f"Looking further from {len(frontier)} entit{'y' if len(frontier) == 1 else 'ies'}: "
                                   + ", ".join(F.label_of(self.store, x) for x in frontier[:6]))

    def _rerun(self, query: str) -> list[dict]:
        """Run a query again as written (no LLM), e.g. the graph's list query after new facts arrived."""
        try:
            _, res = self.store.live_query(query, include_runs=self.runs)
        except (ValueError, SyntaxError, OSError, RuntimeError):
            return []
        if res[0] != "select":
            return []
        return [r for r in ({k: v for k, v in row.items() if v is not None} for row in res[2]) if r]

    def _finish_from_graph(self, q_iri: str, why: str) -> Iterator[dict]:
        """List question: the files added nothing usable, so answer from what the graph already had."""
        ans = self._answer(*self.graph_hit, None) if self.graph_hit else None
        if ans is None:
            set_outcome(self.store, q_iri, "no_data")
            yield not_found(self.gate_reason or why)
            return
        set_outcome(self.store, q_iri, "answered", used_facts=ans.pop("_used"))
        yield step("answer", f"Answered from the graph; the files added nothing new ({why})")
        yield ans

    def _full_bindings(self, query: str) -> list[dict]:
        """The query's rows with ALL variables bound (`SELECT *`). Empty for aggregates/sub-selects."""
        head, body = strip_prefixes(query)
        masked = _mask_literals(body)
        if len(re.findall(r"\bSELECT\b", masked, re.I)) != 1 or re.search(
                r"\bGROUP\s+BY\b|\b(COUNT|SUM|AVG|MIN|MAX|SAMPLE|GROUP_CONCAT)\s*\(", masked, re.I):
            return []
        m = re.search(r"\bSELECT\b.*?(?=\bFROM\b|\bWHERE\b|\{)", masked, re.I | re.S)
        if not m:
            return []
        return self._rerun(head + body[:m.start()] + "SELECT * " + body[m.end():])

    def _route_facts(self, query: str, consts: set[str]) -> list[F.Fact]:
        full = self._full_bindings(query)
        if not full:
            return []
        row_sets = []
        for r in full:
            ents = {v.value for v in r.values() if isinstance(v, ox.NamedNode)}
            lits = {F.norm_literal(v.value) for v in r.values() if isinstance(v, ox.Literal)}
            row_sets.append((ents, lits))
        subjects = set(consts).union(*(e for e, _ in row_sets))
        out, seen = [], set()
        for s in subjects:
            if not F.is_entity(s):
                continue
            for f in F.facts_about(self.store, s, statuses_ok=(V.LIVE, V.PENDING)):
                if f.iri in seen or (f.status == V.PENDING and V.run_id_of(f.graph) not in self.runs):
                    continue
                if f.p not in query and ("kg:" + V.local_name(f.p)) not in query:
                    continue
                hit = False
                if isinstance(f.o, ox.NamedNode):
                    o = f.o.value
                    if s in consts and o in consts:  # both fixed: only if the query states this triple
                        pat = rf"<{re.escape(s)}>\s+(?:<{re.escape(f.p)}>|kg:{re.escape(V.local_name(f.p))})\s+<{re.escape(o)}>"
                        hit = re.search(pat, query) is not None
                    else:
                        hit = any((s in ents or s in consts) and (o in ents or o in consts) for ents, _ in row_sets)
                else:
                    lit = F.norm_literal(f.o.value)
                    hit = any((s in ents or s in consts) and lit in lits for ents, lits in row_sets)
                if hit:
                    seen.add(f.iri)
                    out.append(f)
        return out

    def _used_facts(self, query: str, rows: list[dict]) -> list[F.Fact]:
        iris, literals = set(), set()
        for r in rows:
            for v in r.values():
                if isinstance(v, ox.NamedNode):
                    iris.add(v.value)
                elif isinstance(v, ox.Literal):
                    literals.add(F.norm_literal(v.value))
        # IRIs written into the query itself (e.g. `?c kg:signedBy <…/maria_lopez>`) are part of the
        # matched facts too, even though they never appear in the result rows.
        consts = {x for x in re.findall(r"<([^<>\s]+)>", query) if F.is_entity(x)}
        known = iris | consts
        subjects = known | {e["iri"] for e in self.matched_entities}
        used, seen = [], set()
        for s in subjects:
            if not F.is_entity(s):
                continue
            for f in F.facts_about(self.store, s, statuses_ok=(V.LIVE, V.PENDING)):
                if f.status == V.PENDING and V.run_id_of(f.graph) not in self.runs:
                    continue
                if f.p not in query and ("kg:" + V.local_name(f.p)) not in query:
                    continue
                o_hit = (isinstance(f.o, ox.NamedNode) and f.o.value in iris) or \
                        (isinstance(f.o, ox.Literal) and F.norm_literal(f.o.value) in literals)
                # subject from the rows, object fixed in the query (or the other way round)
                pair_hit = isinstance(f.o, ox.NamedNode) and s in known and f.o.value in known and \
                    (s in iris or f.o.value in iris)
                if (o_hit or pair_hit) and f.iri not in seen:
                    seen.add(f.iri)
                    used.append(f)
        # Multi-hop routes: intermediate entities are often not SELECTed (`SELECT ?fee` over
        # Project <-forProject- ?c -perParcelFee-> ?fee). Re-run the query with every variable bound
        # and count each fact on the route: subject and object both in one row (or fixed in the query).
        for f in self._route_facts(query, consts):
            if f.iri not in seen:
                seen.add(f.iri)
                used.append(f)
        # conflicting facts are shown together
        for f in list(used):
            for c in F.conflicts_of(self.store, f.iri):
                cf = F.get_fact(self.store, c)
                if cf and cf.iri not in seen and cf.status == V.LIVE:
                    seen.add(cf.iri)
                    used.append(cf)
        return used

    def _display_rows(self, rows: list[dict]) -> list[dict]:
        out = []
        for r in rows:
            d = {}
            for k, v in r.items():
                if isinstance(v, ox.NamedNode):
                    d[k] = F.label_of(self.store, v.value)
                elif isinstance(v, ox.Literal):
                    d[k] = v.value
                else:
                    d[k] = v
            out.append(d)
        return out

    def _answer(self, query: str, rows: list[dict], created_graph: str | None) -> dict:
        used = self._used_facts(query, rows)
        vb = ViewBuilder(self.store)
        sources, seen = [], set()
        for f in used:
            for r in F.receipts_of(self.store, f.iri, (V.LIVE, V.PENDING)):
                key = (r.chunk, r.quote)  # one quote can back several facts; show it once
                if key not in seen:
                    seen.add(key)
                    d = r.to_api()
                    path = self.store.value(r.file, V.kg("path"))
                    d["path"] = path.value if path is not None else None
                    sources.append(d)
        pending = any(f.status == V.PENDING for f in used)
        display = self._display_rows(rows)
        if not sources:  # no quotes, no answer
            self.gate_reason = "the matching rows have no source quotes"
            return None
        out = tasks.answer(self.ctx.llm, self.question, display,
                           [{"quote": s["quote"], "file": s.get("path") or s["file"]} for s in sources], pending)
        if not out["answers_question"] or not out["text"].strip():
            self.gate_reason = "the facts found do not answer the question"
            return None
        text = out["text"]
        if pending:
            text += "\n\n(Pending review: these facts are not used by other answers until accepted.)"
        return {
            "type": "answer", "status": "answered", "text": text,
            "rows": [{k: (v.value if hasattr(v, "value") else v) for k, v in r.items()} for r in rows],
            "sources": sources, "used_facts": [vb.fact_edge(f) for f in used],
            "created_graph": created_graph, "_used": [f.iri for f in used],
        }

    # ---- main flow --------------------------------------------------------------------
    def run(self) -> Iterator[dict]:
        ctx = self.ctx
        q_iri = record_question(self.store, self.question)
        yield step("record", f"Recorded question {V.local_name(q_iri)}")
        if ctx.settings.problems():
            msg = "The query agent is not configured: " + " ".join(ctx.settings.problems())
            set_outcome(self.store, q_iri, "failed")
            yield {"type": "error", "message": msg}
            yield {"type": "answer", "status": "failed", "text": msg, "rows": [], "sources": [], "used_facts": []}
            return

        # 1. graph first
        yield step("try_graph", "Looking for the answer in the graph")
        terms = tasks.query_terms(ctx.llm, self.question)
        entities = F.live_entities(self.store)
        classes = live_classes(self.store)
        m = tasks.match(ctx.llm, self.question, terms["names"], terms["type_words"],
                        [{"iri": e["iri"], "label": e["label"], "aliases": e["aliases"]} for e in entities],
                        [{"iri": c["iri"], "label": c["label"]} for c in classes])
        by_iri = {e["iri"]: e for e in entities}
        cls_by_iri = {c["iri"]: c for c in classes}
        self.matched_entities = [by_iri[i] for i in m["entities"]]
        self.matched_classes = [cls_by_iri[i] for i in m["classes"]]
        names = ", ".join(e["label"] for e in self.matched_entities) or "none"
        cnames = ", ".join(c["label"] for c in self.matched_classes) or "none"
        self.is_list = terms.get("list_question", False)
        yield step("match", f"Names {terms['names']}, type words {terms['type_words']} -> entities: {names}; classes: {cnames}"
                            + ("; list question" if self.is_list else ""))

        if self.matched_entities or self.matched_classes:
            # anchors: the matched entities with their own facts, one level in both directions
            desc = describe(self.store, [e["iri"] for e in self.matched_entities], [c["iri"] for c in self.matched_classes],
                            self.question, self.runs, hops=1)
            start, section = self._schema_section()
            yield step("describe", f"Described {len(self.matched_entities)} entities and {len(self.matched_classes)} classes "
                                   f"({len(desc)} known properties and links); schema map: {len(section)} class link(s) "
                                   f"reachable from {', '.join(class_name(c) for c in start) or 'nothing'}")
            query, rows, _, note = self._sparql(desc)
            if self.last_route:
                yield step("sparql", f"Planned route: {self.last_route}")
            if query:
                yield {"type": "sparql", "query": query}
            if self.relaxed:
                yield step("sparql", "No rows with the class filter; dropped it (classes can be inconsistent)")
            # Explore only when a planned query actually ran and came back empty; when the planner already
            # found no route in the map, the neighbours rarely help and the file search follows anyway.
            if not rows and query and not note.startswith("query failed: Only read-only"):
                tried = [{"route": self.last_route, "sparql": query, "result": note or "no rows"}]
                yield step("sparql", f"The planned query found nothing ({note or 'no rows'}); exploring the neighbours")
                yield from self._explore(tried)
                if self.explored[1]:
                    query, rows = self.explored
                    note = ""
            if rows and self.is_list:
                # A list may be incomplete: keep these rows, and also look in the files for more items.
                self.graph_hit = (query, rows)
                yield step("sparql", f"The graph has {len(rows)} item(s); list question, so also searching your files for more")
            ans = self._answer(query, rows, None) if rows and not self.is_list else None
            if ans is not None:
                set_outcome(self.store, q_iri, "answered", used_facts=ans.pop("_used"))
                yield step("answer", "Answered from facts already in the graph")
                yield ans
                return
            if rows and not self.is_list:
                note = self.gate_reason
            if not self.graph_hit:
                yield step("sparql", f"The graph cannot answer yet ({note or 'no rows'}); reading source text")
        else:
            yield step("match", "No matching entities or classes; going to source text")

        # 2. embedding fallback
        retrieval = retrieve(ctx, self.question, list_question=self.is_list)
        if not retrieval.seeds:
            yield step("retrieve", f"No chunk scored above the relevance floor ({ctx.settings.relevance_floor})")
            if self.graph_hit:
                yield from self._finish_from_graph(q_iri, "no other text is close enough")
                return
            set_outcome(self.store, q_iri, "no_data")
            yield not_found("nothing in your files is close enough to the question")
            return
        files = sorted({c["file"] for c in retrieval.chunks})
        yield step("retrieve", f"Reading {len(retrieval.chunks)} chunks from {len(files)} file(s): "
                               + ", ".join(V.local_name(f) for f in files))

        with ctx.lock:
            yield step("extract", "Extracting facts from the chunks")
            ex = Extractor(ctx, self.question, q_iri, retrieval.chunks, self.matched_entities, self.matched_classes)
            res = ex.run()
            if res.properties_offered:
                yield step("extract", f"Offered {len(res.properties_offered)} existing properties for reuse: "
                                      + ", ".join(res.properties_offered[:12]) + ("…" if len(res.properties_offered) > 12 else ""))
            if not res.answerable:
                yield step("extract", f"The retrieved text does not state the answer: {res.reason}. Nothing was stored")
                if self.graph_hit:
                    yield from self._finish_from_graph(q_iri, "the text found states nothing more")
                    return
                set_outcome(self.store, q_iri, "no_data")
                yield not_found(res.reason)
                return
            if res.reused_properties:
                yield step("resolve", "Reused existing properties instead of new names: " + ", ".join(res.reused_properties))
            if res.reused_classes:
                yield step("resolve", "Reused existing classes: " + ", ".join(res.reused_classes))
            if res.upgraded_types:
                yield step("resolve", "Added a specific class to generic entities: " + ", ".join(res.upgraded_types))
            anchor_names = ", ".join(e["label"] for e in self.matched_entities[:3])
            if res.linked:
                yield step("resolve", f"Linked the new facts to {anchor_names}: " + "; ".join(res.linked[:5]))
            if res.still_unlinked:
                yield step("resolve", f"Not connected to {anchor_names} (the text states no link): "
                                      + ", ".join(res.still_unlinked[:5]))
            yield step("resolve", f"{len(res.entities)} grounded entities ({len(res.new_entities)} new); "
                                  f"{len(res.dropped)} item(s) dropped" + (": " + "; ".join(res.dropped[:5]) if res.dropped else ""))
            created_graph = V.graph_id_of_run(res.run_id)
            if res.run_id:
                self.runs = (res.run_id,) if not ctx.settings.auto_accept else ()
                yield step("insert", f"Inserted {len(res.created_facts)} new fact(s) into {created_graph}"
                                     + (f" (pending review)" if not ctx.settings.auto_accept else ""))
                yield {"type": "triples", "graph_id": created_graph, **graph_diff(self.store, res.run_id)}

        if not res.created_facts and not res.reused_facts and self.graph_hit:
            yield from self._finish_from_graph(q_iri, "no new fact passed the checks")
            return
        if not res.created_facts and not res.reused_facts:
            set_outcome(self.store, q_iri, "no_data", created_graph=V.g_enrich(res.run_id) if res.run_id else None)
            reason = "no fact passed the checks" + (f" ({'; '.join(res.dropped[:3])})" if res.dropped else "")
            yield not_found(reason)
            return

        # 3. second SPARQL run, using the new facts
        touched = {d["s"] for d in res.inserted} | {d["o"] for d in res.inserted if d.get("o") and F.is_entity(d["o"])}
        all_ents = {e["iri"]: e for e in F.live_entities(self.store, self.runs)}
        for e in sorted(touched):
            if e in all_ents and e not in {x["iri"] for x in self.matched_entities}:
                self.matched_entities.append(all_ents[e])
        desc = describe(self.store, [e["iri"] for e in self.matched_entities], [c["iri"] for c in self.matched_classes],
                        self.question, self.runs, hops=1)
        # the schema map rebuilt itself (store counter moved), so the new facts are in the route plan
        query, rows, _, note = self._sparql(desc)
        if self.last_route:
            yield step("sparql", f"Planned route: {self.last_route}")
        if query:
            yield {"type": "sparql", "query": query}
        if not rows:
            yield step("sparql", f"No rows ({note or 'empty result'}); retrying with the inserted triples")
            query, rows, _, note = self._sparql(desc, res.inserted)
            if query:
                yield {"type": "sparql", "query": query}
        if self.graph_hit:
            # Same list query as before, now over the new facts too; keep whichever finds more items.
            old_query = self.graph_hit[0]
            old_rows = self._rerun(old_query)
            if len(old_rows) > len(rows):
                query, rows = old_query, old_rows
            yield step("sparql", f"List: {len(rows)} item(s) after searching the files "
                                 f"(the graph had {len(self.graph_hit[1])})")
        created = res.created_facts
        ans = self._answer(query, rows, created_graph) if rows else None
        if rows and ans is None:
            # The new facts turned out not to answer the question: retract them (rejected = hidden, kept in history).
            if res.run_id:
                with self.ctx.lock:
                    review.reject(self.store, res.run_id)
            yield step("answer", f"Not answered: {self.gate_reason}; the facts stored for this question were rejected")
            if self.graph_hit:
                yield from self._finish_from_graph(q_iri, "the new facts did not answer the question")
                return
            set_outcome(self.store, q_iri, "no_data", created_graph=V.g_enrich(res.run_id) if res.run_id else None)
            yield not_found(self.gate_reason)
            return
        if ans is not None:
            set_outcome(self.store, q_iri, "answered", created_graph=V.g_enrich(res.run_id), created_facts=created,
                        used_facts=ans.pop("_used"))
            yield step("answer", "Answered from the enriched graph")
            yield ans
            return
        if self.graph_hit:
            yield from self._finish_from_graph(q_iri, "the new facts could not be queried")
            return
        set_outcome(self.store, q_iri, "failed", created_graph=V.g_enrich(res.run_id), created_facts=created)
        lines = [f"{d['s_label']} {V.local_name(d['p'])} {d.get('o_label') or d.get('value')}" for d in res.inserted]
        yield {"type": "answer", "status": "failed",
               "text": "I couldn't answer from the graph. Extracted for review:\n" + "\n".join(f"- {x}" for x in lines),
               "rows": [], "sources": [], "used_facts": [], "created_graph": created_graph}


def run_query(ctx: AppContext, question: str) -> Iterator[dict]:
    """All events for one question, always ending with {type: done}."""
    from .. import tracing
    from .hybrid import finish_question_trace

    agent = QueryAgent(ctx, question)
    final = None
    with tracing.trace("question", as_type="agent", input={"question": question}, tags=["graph_first"],
                       metadata={"query_mode": "graph_first"}) as root:
        try:
            for ev in agent.run():
                ev.pop("_used", None)
                if ev.get("type") == "answer":
                    final = ev
                yield ev
        except Exception as e:  # report and finish the stream cleanly
            msg = f"{e.__class__.__name__}: {e}"
            yield {"type": "error", "message": msg}
            final = {"type": "answer", "status": "failed", "text": f"Query failed: {msg}", "rows": [], "sources": [],
                     "used_facts": []}
            yield final
        if root:
            finish_question_trace(root, agent, final, "graph_first")
    yield {"type": "done"}
