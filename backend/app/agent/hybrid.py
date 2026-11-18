"""Hybrid query agent: the graph and the text are searched in parallel and answer together.

record -> understand (names, kinds, shape, needs_links; match to the graph)
       -> in parallel:  graph side  (planned SPARQL route; links followed only when the question needs
                                     them, to any depth; facts of the matched entities)
                        text side   (embedding search, boosted by chunks that mention the matched entities)
       -> compose (one answer from facts F1.. and passages C1..; every sentence cites evidence)
       -> verify in code (quotes must be in the passage / fact; numbers must be stated)
       -> answer: answered | partial | no_data
       -> learn in the background (a job): relational facts from the cited passages go into the graph.

Explanations (why / how / summary) are answered from the text and are NOT turned into facts.
"""
from __future__ import annotations

import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Iterator

import numpy as np
import pyoxigraph as ox

from .. import tracing
from ..graph import facts as F
from ..graph import vocab as V
from ..graph.ontology import live_classes
from ..graph.views import ViewBuilder, graph_diff
from ..llm import tasks
from ..llm.base import LLMError
from ..state import AppContext
from .describe import _incoming, describe
from .extraction import Extractor, quote_check, retrieve
from .query import NO_DATA_TEXT, QueryAgent, not_found, step
from .questions import record_question, set_outcome

PATH_MAX = 6  # safety cap for "how is X connected to Y" (not a design limit)
DIRECT_FACTS = 25  # facts per matched entity sent as context
MENTION_BOOST = 0.1  # text search: chunks mentioning a matched entity
CHUNKS_NARROW = 8  # fact / yes-no / why / how
CHUNKS_WIDE = 16  # list / comparison / negation / connection / summary
WIDE_SHAPES = frozenset({"list", "comparison", "negation", "connection", "summary"})


class HybridAgent(QueryAgent):
    def __init__(self, ctx: AppContext, question: str):
        super().__init__(ctx, question)
        self.shape = "fact"
        self.needs_links = False
        self.timings: dict[str, float] = {}
        self.cited = (0, 0)  # facts, passages cited by the shown answer (for the trace)

    # ---- traced wrappers (run in the search threads) ---------------------------------------
    def _traced_graph_side(self) -> dict:
        with tracing.observation("graph_side", as_type="retriever",
                                 input={"entities": [e["label"] for e in self.matched_entities],
                                        "classes": [c["label"] for c in self.matched_classes],
                                        "shape": self.shape, "needs_links": self.needs_links}) as sp:
            g = self._graph_side()
            if sp:
                sp.update(output={"facts": [_fact_line(self.store, f) for f in list(g["facts"].values())[:60]],
                                  "fact_count": len(g["facts"]), "rows": len(g["rows"]), "sparql": g["query"],
                                  "route": self.last_route or None,
                                  "steps": [ev.get("message") for ev in g["events"] if ev.get("message")]},
                          metadata={"secs": round(g["secs"], 2)})
            return g

    def _traced_text_side(self) -> dict:
        with tracing.observation("text_side", as_type="retriever", input={"question": self.question}) as sp:
            txt = self._text_side()
            if sp:
                sp.update(output={"passages": [{"file": self._path(c["file"]), "score": c["score"],
                                                "chunk": V.local_name(c["iri"]), "text": tracing.preview(c["text"], 240)}
                                               for c in txt["chunks"]],
                                  "steps": [ev.get("message") for ev in txt["events"] if ev.get("message")]},
                          metadata={"secs": round(txt["secs"], 2)})
            return txt

    # ---- graph side ---------------------------------------------------------------------
    def _graph_side(self) -> dict:
        t = time.time()
        events: list[dict] = []
        facts: dict[str, F.Fact] = {}
        rows: list[dict] = []
        query = None
        ents = [e["iri"] for e in self.matched_entities]
        if not ents and not self.matched_classes:
            events.append(step("try_graph", "Graph: no matching entities or classes"))
            return {"events": events, "facts": facts, "rows": rows, "query": None, "secs": time.time() - t}

        # 1. the matched entities' own facts (both directions); no neighbours unless links are needed
        for e in ents:
            own = F.facts_about(self.store, e) + _incoming(self.store, e, self.runs)
            for f in [f for f in own if f.status == V.LIVE][:DIRECT_FACTS]:
                facts.setdefault(f.iri, f)

        # 2. a planned query over the schema map, for questions the graph leads
        if self.shape in tasks.GRAPH_LED:
            try:
                query, rows = self._planned_route(ents, events)
            except LLMError as e:  # a failed planning call never blocks the answer: own facts + text remain
                events.append(step("sparql", f"Graph: route planning failed ({str(e)[:120]}); "
                                             "answering from the entities' own facts and the text"))
                query, rows = None, []
            if rows:
                for f in self._used_facts(query, rows):
                    facts.setdefault(f.iri, f)

        # 4. "how is X connected to Y": the shortest real chains between the two, any length (safety cap)
        if self.shape == "connection" and len(ents) >= 2:
            chain = shortest_path(self.store, ents[0], ents[1])
            if chain:
                for f in chain:
                    facts.setdefault(f.iri, f)
                events.append(step("sparql", f"Graph: connection found, {len(chain)} link(s): "
                                             + " · ".join(_fact_line(self.store, f) for f in chain)))
            else:
                events.append(step("sparql", f"Graph: no chain of up to {PATH_MAX} links between them"))

        # conflicting facts always travel together
        for f in list(facts.values()):
            for c in F.conflicts_of(self.store, f.iri):
                cf = F.get_fact(self.store, c)
                if cf and cf.status == V.LIVE:
                    facts.setdefault(cf.iri, cf)
        secs = time.time() - t
        events.append(step("try_graph", f"Graph side: {len(facts)} fact(s) as evidence ({secs:.1f}s)"))
        return {"events": events, "facts": facts, "rows": rows, "query": query, "secs": secs}

    def _planned_route(self, ents: list[str], events: list[dict]) -> tuple[str | None, list[dict]]:
        """A planned query over the schema map; links are followed further only when the question needs them."""
        desc = describe(self.store, ents, [c["iri"] for c in self.matched_classes], self.question, self.runs, hops=1)
        query, rows, _, note = self._sparql(desc)
        if self.last_route:
            events.append(step("sparql", f"Graph: planned route {self.last_route}"))
        if query:
            events.append({"type": "sparql", "query": query})
        if self.relaxed:
            events.append(step("sparql", "Graph: dropped a class filter to get rows (classes can be inconsistent)"))
        # follow links further only when the question needs them and the plan found nothing
        if not rows and query and self.needs_links:
            tried = [{"route": self.last_route, "sparql": query, "result": note or "no rows"}]
            for ev in self._explore(tried):
                events.append(ev)
            if self.explored[1]:
                query, rows = self.explored
        events.append(step("sparql", f"Graph: {len(rows)} row(s)" + ("" if rows else f" ({note or 'no rows'})")))
        return query, rows

    # ---- text side ---------------------------------------------------------------------
    def _text_side(self) -> dict:
        t = time.time()
        ctx = self.ctx
        wide = self.shape in WIDE_SHAPES or self.is_list
        cap = CHUNKS_WIDE if wide else CHUNKS_NARROW
        qv = ctx.embedder.embed_one(self.question)
        base = retrieve(ctx, self.question, list_question=wide, qv=qv)
        scored: dict[str, float] = {c["iri"]: c["score"] for c in base.chunks}
        texts = {c["iri"]: c for c in base.chunks}
        # graph-guided: passages that mention a matched entity, scored on their own similarity + a boost
        statuses = self.store.statuses()
        floor = ctx.settings.relevance_floor * 0.8
        boosted = 0
        for e in self.matched_entities:
            for q in self.store.quads(p=V.kg("mentions"), o=ox.NamedNode(e["iri"])):
                cid = q.subject.value
                if "/chunk/" not in cid or statuses.get(V.file_iri(F.chunk_file_id(cid)), V.LIVE) != V.LIVE:
                    continue
                got = ctx.vectors.get(cid)
                if got is None:
                    continue
                sim = float(np.dot(np.asarray(got[0]), np.asarray(qv)))
                if sim < floor:
                    continue
                score = sim + MENTION_BOOST
                if score > scored.get(cid, -1):
                    if cid not in texts:
                        text = self.store.value(cid, V.kg("content"))
                        texts[cid] = {"iri": cid, "file": V.file_iri(F.chunk_file_id(cid)),
                                      "text": text.value if text else ""}
                        boosted += 1
                    scored[cid] = score
        picked = sorted(scored, key=lambda c: -scored[c])[:cap]
        chunks = [{**texts[c], "score": round(scored[c], 4)} for c in picked]
        secs = time.time() - t
        files = sorted({V.local_name(c["file"]) for c in chunks})
        msg = (f"Text side: {len(chunks)} passage(s) from {len(files)} file(s)"
               + (f", {boosted} found through the matched entities" if boosted else "")
               + f" ({secs:.1f}s)" + (": " + ", ".join(files) if files else ""))
        return {"events": [step("retrieve", msg)], "chunks": chunks, "secs": secs}

    # ---- main flow -----------------------------------------------------------------------
    def run(self) -> Iterator[dict]:
        ctx = self.ctx
        t0 = time.time()
        # 0. a running Sync (or another write) holds the store lock: wait for it, so the question is not
        #    answered from a half-built graph and index (every store write waits on this lock anyway)
        if not ctx.lock.acquire(blocking=False):
            t = time.time()
            yield step("record", "Waiting for a running sync or graph update to finish")
            ctx.lock.acquire()
            self.timings["wait"] = time.time() - t
        ctx.lock.release()
        q_iri = record_question(self.store, self.question)
        yield step("record", f"Recorded question {V.local_name(q_iri)}")
        if ctx.settings.problems():
            msg = "The query agent is not configured: " + " ".join(ctx.settings.problems())
            set_outcome(self.store, q_iri, "failed")
            yield {"type": "error", "message": msg}
            yield {"type": "answer", "status": "failed", "text": msg, "rows": [], "sources": [], "used_facts": []}
            return

        # 1. understand the question
        t = time.time()
        with tracing.observation("understand", input={"question": self.question}) as sp:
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
            self.shape, self.needs_links = terms["shape"], terms["needs_links"]
            self.is_list = terms["list_question"]
            sp.update(output={"shape": self.shape, "needs_links": self.needs_links, "list_question": self.is_list,
                              "names": terms["names"], "type_words": terms["type_words"],
                              "matched_entities": [e["label"] for e in self.matched_entities],
                              "matched_classes": [c["label"] for c in self.matched_classes],
                              "graph_entities": len(entities), "graph_classes": len(classes)})
        self.timings["understand"] = time.time() - t
        lead = "graph" if self.shape in tasks.GRAPH_LED else "text"
        yield step("match", f"Question shape: {self.shape} ({lead} leads"
                            + ("; follows links" if self.needs_links else "") + "). Entities: "
                            + (", ".join(e["label"] for e in self.matched_entities) or "none") + "; classes: "
                            + (", ".join(c["label"] for c in self.matched_classes) or "none")
                            + f" ({self.timings['understand']:.1f}s)")

        # 2. graph and text in parallel
        t = time.time()
        with ThreadPoolExecutor(max_workers=2) as pool:
            # each side runs in a copy of this context, so its spans and LLM calls nest under this question's trace
            fg = pool.submit(tracing.bind(self._traced_graph_side))
            ft = pool.submit(tracing.bind(self._traced_text_side))
            g, txt = fg.result(), ft.result()
        self.timings["graph"], self.timings["text"] = g["secs"], txt["secs"]
        self.timings["search"] = time.time() - t
        for ev in g["events"] + txt["events"]:
            yield ev

        facts = list(g["facts"].values())
        chunks = txt["chunks"]
        if not facts and not chunks:
            set_outcome(self.store, q_iri, "no_data")
            yield self._finish(not_found("nothing in your files or the graph is close enough to the question"), t0)
            return

        # 3. compose one answer from both, then verify every sentence in code
        t = time.time()
        f_ids = {f"F{i + 1}": f for i, f in enumerate(facts)}
        c_ids = {f"C{i + 1}": c for i, c in enumerate(chunks)}
        fact_payload, fact_quotes = self._fact_payload(f_ids)
        chunk_payload = [{"id": cid, "file": self._path(c["file"]), "file_summary": self._summary(c["file"]),
                          "text": c["text"]} for cid, c in c_ids.items()]
        with tracing.observation("compose", input={"facts": len(fact_payload), "passages": len(chunk_payload)}) as sp:
            out = tasks.compose_answer(ctx.llm, self.question, self.shape, fact_payload, chunk_payload,
                                       graph_leads=self.shape in tasks.GRAPH_LED)
            self.timings["compose"] = time.time() - t
            kept, dropped, cited_facts, cited_chunks = self._verify(out["sentences"], f_ids, c_ids, fact_quotes)
            sp.update(output={"status": out["status"], "sentences": len(out["sentences"]), "kept": len(kept),
                              "dropped_without_evidence": dropped, "cited_facts": cited_facts,
                              "cited_passages": cited_chunks, "missing": out["missing"], "reason": out["reason"]})
        considered = list(kept)  # what the answer step cited, before the review: the basis of a "why not"
        if dropped:
            yield step("answer", f"Dropped {len(dropped)} claim(s) that cite no evidence: "
                                 + " | ".join(d[:90] for d in dropped[:3]))
        # independent review of the whole answer: claims match their sources, calculations use stated inputs
        # and are correct, explanations add nothing new, and the answer answers THIS question
        review_why = ""
        if kept and out["status"] != "not_found":
            t = time.time()
            all_ev = list(dict.fromkeys(x for k in kept for x in k.get("_evidence_text", [])))
            items = [{"id": f"S{n + 1}", "kind": k["kind"], "sentence": k["text"],
                      "evidence": k.get("_evidence_text") or (all_ev if k["kind"] == "explanation" else [])}
                     for n, k in enumerate(kept)]
            with tracing.observation("review", as_type="evaluator", input={"sentences": len(items)}) as sp:
                review = tasks.check_answer(ctx.llm, self.question, items)
                sp.update(output={"answers_question": review["answers_question"], "why": review["why"],
                                  "verdicts": {it["id"]: {"ok": review["verdicts"][it["id"]]["ok"],
                                                          "why": review["verdicts"][it["id"]]["why"],
                                                          "kind": it["kind"],
                                                          "sentence": tracing.preview(it["sentence"], 200)}
                                               for it in items}})
            self.timings["check"] = time.time() - t
            bad = [(k, review["verdicts"][it["id"]]["why"]) for it, k in zip(items, kept)
                   if not review["verdicts"][it["id"]]["ok"]]
            if bad:
                yield step("answer", f"Review removed {len(bad)} sentence(s): "
                                     + " | ".join(f"{k['text'][:100]} ({why[:200]})" for k, why in bad[:3]))
            kept = [k for it, k in zip(items, kept) if review["verdicts"][it["id"]]["ok"]]
            if not any(k["kind"] != "explanation" for k in kept):
                kept = []  # explanations never stand alone
            if kept and not review["answers_question"]:
                yield step("answer", f"Review: the answer does not address the question ({review['why'][:200]})")
                review_why = review["why"] or "the evidence found answers a different question"
                kept = []
            cited_facts = [i for i in cited_facts if any(e["id"] == i for k in kept for e in k["evidence"])]
            cited_chunks = [i for i in cited_chunks if any(e["id"] == i for k in kept for e in k["evidence"])]
        status = out["status"]
        if not kept or status == "not_found":
            reason = review_why or out["reason"] or out["missing"] or ("no sentence passed the review" if not kept else "")
            set_outcome(self.store, q_iri, "no_data")
            yield step("answer", f"Not in your files ({self.timings['compose']:.1f}s)")
            ans = not_found(reason or "the evidence found does not answer the question")
            why = self._why_evidence(considered, f_ids, c_ids)
            if why["chunks"] or why["facts"]:
                ans["why_evidence"] = why
            yield self._finish(ans, t0)
            return

        for k in kept:
            k.pop("_evidence_text", None)
        text = " ".join(s["text"] for s in kept)
        if status == "partial" and out["missing"]:
            text += f"\n\nNot stated in your files: {out['missing']}"
        sources = self._sources(kept, f_ids, c_ids)
        self.cited = (len(cited_facts), len(cited_chunks))
        vb = ViewBuilder(self.store)
        used = [f_ids[i] for i in cited_facts]
        set_outcome(self.store, q_iri, "answered" if status == "answered" else "partial", used_facts=[f.iri for f in used])
        yield step("answer", f"{'Answered' if status == 'answered' else 'Partly stated'} from "
                             f"{len(cited_facts)} fact(s) and {len(cited_chunks)} passage(s) "
                             f"({self.timings['compose']:.1f}s)")

        # 4. learn in the background: relational facts from the cited passages (never explanations)
        learn_job = None
        if self.shape in tasks.GRAPH_LED and cited_chunks:
            learn_chunks = [c_ids[i] for i in cited_chunks]
            learn_job = start_learning(ctx, self.question, q_iri, learn_chunks, list(self.matched_entities),
                                       list(self.matched_classes), status)
            yield step("learn", f"Learning facts from {len(learn_chunks)} cited passage(s) in the background")
        answer = {
            "type": "answer", "status": "answered" if status == "answered" else "partial", "text": text,
            "rows": [{k: (v.value if hasattr(v, "value") else v) for k, v in r.items()} for r in g["rows"]],
            "sources": sources, "used_facts": [vb.fact_edge(f) for f in used], "created_graph": None,
            "missing": out["missing"] if status == "partial" else "", "shape": self.shape,
            "learn_job": learn_job,
        }
        yield self._finish(answer, t0)

    # ---- helpers ---------------------------------------------------------------------------
    def _finish(self, answer: dict, t0: float) -> dict:
        self.timings["total"] = time.time() - t0
        answer["timings"] = {k: round(v, 1) for k, v in self.timings.items()}
        return answer

    def _passage_text(self, chunk_iri: str, file_iri: str, text: str | None = None) -> str:
        if text is None:
            v = self.store.value(chunk_iri, V.kg("content"))
            text = v.value if v is not None else ""
        summary = self._summary(file_iri)
        return (f"Passage from {self._path(file_iri)}" + (f" (file summary: {summary})" if summary else "")
                + f": {text}")

    def _summary(self, file_iri: str) -> str:
        cache = self.__dict__.setdefault("_summaries", {})
        if file_iri not in cache:
            v = self.store.value(file_iri, V.kg("summary"))
            cache[file_iri] = v.value if v is not None else ""
        return cache[file_iri]

    def _path(self, file_iri: str) -> str:
        p = self.store.value(file_iri, V.kg("path"))
        return p.value if p is not None else V.local_name(file_iri)

    def _fact_payload(self, f_ids: dict[str, F.Fact]) -> tuple[list[dict], dict[str, list[dict]]]:
        rev = {f.iri: i for i, f in f_ids.items()}
        payload, quotes = [], {}
        for fid, f in f_ids.items():
            rs = F.receipts_of(self.store, f.iri, (V.LIVE, V.PENDING))
            quotes[fid] = [{"quote": r.quote, "chunk": r.chunk, "file": r.file} for r in rs]
            payload.append({
                "id": fid, "statement": _fact_line(self.store, f),
                "quotes": [{"quote": r.quote, "file": self._path(r.file)} for r in rs],
                **({"conflicts_with": [rev[c] for c in F.conflicts_of(self.store, f.iri) if c in rev]}
                   if F.conflicts_of(self.store, f.iri) else {}),
            })
        return payload, quotes

    def _verify(self, sentences, f_ids, c_ids, fact_quotes):
        """Claims and calculations must cite at least one real evidence id (a passage or a fact we sent);
        explanations need none.

        No content rules here: whether the evidence states the sentence and answers the question is judged
        by the separate support check, which sees the FULL passage text (not the quote the answer wrote)."""
        kept, dropped, cited_f, cited_c = [], [], [], []
        for s in sentences:
            valid, ev_text = [], []
            for e in s["evidence"]:
                i = e["id"]
                if i in c_ids:
                    valid.append(e)
                    # the file summary says what a section is about (a "## Leadership" section does not name
                    # the company it belongs to); the claim itself must still be stated in the passage
                    ev_text.append(self._passage_text(c_ids[i]["iri"], c_ids[i]["file"], c_ids[i]["text"]))
                elif i in f_ids:
                    valid.append(e)
                    ev_text.append("Fact: " + _fact_line(self.store, f_ids[i]))
                    for q in fact_quotes.get(i, []):
                        ev_text.append(f"Quote for that fact: {q['quote']}")
                        # the full passage the quote came from (a table row alone lacks its headers and sheet name)
                        ev_text.append(self._passage_text(q["chunk"], q["file"]))
            if not valid and s.get("kind", "claim") != "explanation":
                dropped.append(s["text"])  # a claim or calculation must cite its evidence
                continue
            kept.append({**s, "evidence": valid, "_evidence_text": list(dict.fromkeys(ev_text))})
            for e in valid:
                if e["id"] in f_ids and e["id"] not in cited_f:
                    cited_f.append(e["id"])
                if e["id"] in c_ids and e["id"] not in cited_c:
                    cited_c.append(e["id"])
        return kept, dropped, cited_f, cited_c

    def _why_evidence(self, considered, f_ids, c_ids) -> dict:
        """Passages and facts the answer step cited before the review rejected it: what a "not in your
        files" reason is based on. Shown in the graph as its own highlight; never stored as facts."""
        chunks, facts, seen = [], [], set()
        vb = ViewBuilder(self.store)
        for k in considered:
            for e in k["evidence"]:
                i = e["id"]
                if i in seen:
                    continue
                seen.add(i)
                if i in c_ids:
                    c = c_ids[i]
                    chunks.append({"chunk": c["iri"], "file": c["file"], "path": self._path(c["file"])})
                elif i in f_ids:
                    facts.append(vb.fact_edge(f_ids[i]))
        return {"chunks": chunks, "facts": facts}

    def _sources(self, kept, f_ids, c_ids) -> list[dict]:
        out, seen = [], set()

        def add(quote, chunk, file_iri, statement=None, status=V.LIVE):
            key = (chunk, quote)
            if not quote or key in seen:
                return
            seen.add(key)
            out.append({"statement": statement, "quote": quote, "chunk": chunk, "file": file_iri,
                        "path": self._path(file_iri), "status": status})

        for s in kept:
            for e in s["evidence"]:
                if e["id"] in c_ids:
                    c = c_ids[e["id"]]
                    q = e.get("quote") or ""
                    shown = q if q and quote_check(q, c["text"]) else " ".join(c["text"].split())[:300]
                    add(shown, c["iri"], c["file"])
                elif e["id"] in f_ids:
                    for r in F.receipts_of(self.store, f_ids[e["id"]].iri, (V.LIVE, V.PENDING)):
                        add(r.quote, r.chunk, r.file, r.fact, r.status)
        return out


# ---- graph helpers -------------------------------------------------------------------------
def _fact_line(store, f: F.Fact) -> str:
    o = F.label_of(store, f.o.value) if isinstance(f.o, ox.NamedNode) else f.o.value
    return f"{F.label_of(store, f.s)} --{V.local_name(f.p)}--> {o}"


def shortest_path(store, a: str, b: str, max_len: int = PATH_MAX) -> list[F.Fact]:
    """Shortest chain of live entity-to-entity facts between a and b (either direction), or []."""
    adj: dict[str, list[tuple[str, F.Fact]]] = {}
    for f in F.all_facts(store, (V.LIVE,)):
        if isinstance(f.o, ox.NamedNode) and F.is_entity(f.o.value) and F.is_entity(f.s):
            adj.setdefault(f.s, []).append((f.o.value, f))
            adj.setdefault(f.o.value, []).append((f.s, f))
    prev: dict[str, tuple[str, F.Fact] | None] = {a: None}
    queue = deque([(a, 0)])
    while queue:
        node, d = queue.popleft()
        if node == b:
            break
        if d >= max_len:
            continue
        for nxt, f in adj.get(node, []):
            if nxt not in prev:
                prev[nxt] = (node, f)
                queue.append((nxt, d + 1))
    if b not in prev:
        return []
    chain, node = [], b
    while prev[node] is not None:
        node, f = prev[node]
        chain.append(f)
    return list(reversed(chain))


# ---- background learning ------------------------------------------------------------------
def start_learning(ctx: AppContext, question: str, q_iri: str, chunks: list[dict], matched_entities: list[dict],
                   matched_classes: list[dict], answer_status: str) -> str:
    """Extract relational facts from the cited passages in a background job; returns the job id."""

    def work(progress) -> dict:
        # runs in the job thread inside a copy of the question's context (tracing.bind below), so this span and
        # the extraction's LLM calls are children of the question's trace, even after the answer was sent
        with tracing.observation("learn", as_type="chain", input={
                "question": question, "passages": [V.local_name(c["iri"]) for c in chunks]}) as sp:
            out = _learn(progress)
            sp.update(output={k: out.get(k) for k in ("graph_id", "created", "reused", "changes", "note", "pending")})
            return out

    def _learn(progress) -> dict:
        progress(0.1, "Extracting facts from the cited passages")
        # The model call runs without the store lock (it only reads); only the writes take the lock, so the
        # next question is never blocked behind a slow extraction.
        res = Extractor(ctx, question, q_iri, chunks, matched_entities, matched_classes).run(write_lock=ctx.lock)
        if not res.run_id:
            return {"graph_id": None, "nodes": [], "edges": [], "created": 0, "reused": 0,
                    "changes": [], "note": res.reason or "no new relational facts"}
        gid = V.graph_id_of_run(res.run_id)
        set_outcome(ctx.store, q_iri, "answered" if answer_status == "answered" else "partial",
                    created_graph=V.g_enrich(res.run_id), created_facts=res.created_facts)
        diff = graph_diff(ctx.store, res.run_id)
        return {"graph_id": gid, **diff, "created": len(res.created_facts), "reused": len(res.reused_facts),
                "changes": change_lines(ctx.store, res), "pending": not ctx.settings.auto_accept}

    return ctx.jobs.start(tracing.bind(work)).id


def change_lines(store, res) -> list[str]:
    """What the new facts changed about existing knowledge: conflicts, new information, extra evidence."""
    lines = []
    new_ents = set(res.new_entities)
    for iri in res.created_facts:
        f = F.get_fact(store, iri)
        if f is None:
            continue
        conflicts = [F.get_fact(store, c) for c in F.conflicts_of(store, iri)]
        conflicts = [c for c in conflicts if c is not None and c.status == V.LIVE]
        if conflicts:
            for c in conflicts:
                lines.append(f"Conflict: {_fact_line(store, f)} vs {_fact_line(store, c)}")
        elif f.s not in new_ents:
            lines.append(f"New information about {F.label_of(store, f.s)}: {_fact_line(store, f)}")
        else:
            lines.append(f"New: {_fact_line(store, f)}")
    for iri in dict.fromkeys(res.reused_facts):
        f = F.get_fact(store, iri)
        if f is not None:
            lines.append(f"More evidence for: {_fact_line(store, f)}")
    return lines


def run_hybrid(ctx: AppContext, question: str) -> Iterator[dict]:
    """All events for one question, always ending with {type: done}."""
    agent = HybridAgent(ctx, question)
    final = None
    with tracing.trace("question", as_type="agent", input={"question": question}, tags=["hybrid"],
                       metadata={"query_mode": "hybrid"}) as root:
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
            finish_question_trace(root, agent, final, "hybrid")
    yield {"type": "done"}


def finish_question_trace(root, agent, final: dict | None, mode: str) -> None:
    """The question trace's output (answer + status) and metadata (shape, matches, outcome, timings, counts)."""
    final = final or {}
    status = final.get("status") or "failed"
    facts, passages = getattr(agent, "cited", (0, 0))
    meta = {
        "query_mode": mode,
        "shape": getattr(agent, "shape", None),
        "needs_links": getattr(agent, "needs_links", None),
        "list_question": getattr(agent, "is_list", None),
        "matched_entities": [e["label"] for e in getattr(agent, "matched_entities", [])],
        "matched_classes": [c["label"] for c in getattr(agent, "matched_classes", [])],
        "outcome": status,
        "timings": final.get("timings") or {k: round(v, 1) for k, v in getattr(agent, "timings", {}).items()},
        "facts_cited": facts,
        "passages_cited": passages,
        "sources": len(final.get("sources") or []),
        "used_facts": len(final.get("used_facts") or []),
        "learn_job": final.get("learn_job"),
    }
    root.update(output={"status": status, "text": final.get("text", ""), "missing": final.get("missing") or None,
                        "reason": final.get("reason") or None}, metadata=meta)
    root.trace_metadata(outcome=status, shape=meta["shape"], needs_links=meta["needs_links"],
                        matched_entities=meta["matched_entities"], facts_cited=meta["facts_cited"],
                        passages_cited=passages, total_s=(meta["timings"] or {}).get("total"))
    root.trace_tags([tracing._env, "question", mode, f"outcome:{status}"])


__all__ = ["HybridAgent", "run_hybrid", "shortest_path", "start_learning", "change_lines", "NO_DATA_TEXT"]
