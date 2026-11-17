from app.agent.query import NO_DATA_TEXT, run_query
from app.graph import facts as F
from app.graph import review
from app.graph import vocab as V
from app.ingest.sync import run_sync

QUESTION = "What does the Acme hosting contract cost per year?"
QUOTE = "EUR 50,000 per year"


def extract_handler(quote=QUOTE, extra_facts=()):
    def handler(payload):
        chunk = next(c["id"] for c in payload["chunks"] if "50,000" in c["text"])
        acme = next(e["iri"] for e in payload["entities_in_chunks"] if e["label"] == "Acme Corp")
        return {
            "answerable": True,
            "entities": [
                {"key": "k", "label": "Acme hosting contract", "class": {"choice": "new", "label": "Contract",
                                                                         "description": "A signed agreement"}},
                {"key": "a", "label": "Acme Corp", "existing": acme},
                {"key": "d", "label": "Deloitte", "class": {"choice": "existing", "label": "Organization"}},
            ],
            "facts": [
                {"subject": "k", "property": {"name": "annualCost", "kind": "datatype", "description": "Yearly cost"},
                 "object": {"value": "50000", "datatype": "xsd:decimal"}, "receipts": [{"chunk": chunk, "quote": quote}]},
                {"subject": "k", "property": {"name": "supplier", "kind": "object"},
                 "object": {"entity": "a"}, "receipts": [{"chunk": chunk, "quote": "Acme Corp will provide cloud hosting"}]},
                {"subject": "d", "property": {"name": "auditor"}, "object": {"entity": "a"},
                 "receipts": [{"chunk": chunk, "quote": "Deloitte audits Acme"}]},
                *extra_facts,
            ],
        }
    return handler


def events(ctx, q=QUESTION):
    evs = list(run_query(ctx, q))
    assert evs[-1] == {"type": "done"}
    return evs


def answer_of(evs):
    return next(e for e in evs if e["type"] == "answer")


def test_fallback_extracts_then_answers_from_sparql(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx)
    stages = [e["stage"] for e in evs if e["type"] == "step"]
    assert stages[0] == "record" and "retrieve" in stages and "extract" in stages and "insert" in stages
    ans = answer_of(evs)
    assert ans["status"] == "answered", ans
    assert ans["created_graph"].startswith("enrich/q-")
    assert any("50000" in str(r.values()) for r in ans["rows"])
    assert QUOTE in {s["quote"] for s in ans["sources"]}
    assert ans["used_facts"]
    triples = next(e for e in evs if e["type"] == "triples")
    assert any(n["label"] == "Acme hosting contract" for n in triples["nodes"])
    # used_facts edge ids are the same ids as in the triples event
    assert {e["id"] for e in ans["used_facts"]} <= {e["id"] for e in triples["edges"]}
    # grounded entities only: Deloitte is only in the "LLM output", never in a chunk
    labels = {e["label"] for e in F.live_entities(ctx.store)}
    assert "Deloitte" not in labels and "Acme hosting contract" in labels
    # proposed class landed in the ontology, accepted (auto-accept on)
    assert ctx.store.value(V.kg("Contract"), V.kg("termStatus"), V.G_ONTOLOGY).value == "accepted"
    # questions graph records outcome, created and used facts
    q = ctx.store.quads(p=V.RDF_TYPE, o=F.iri(V.kg("Question")), g=V.G_QUESTIONS)[0].subject.value
    assert ctx.store.value(q, V.kg("outcome"), V.G_QUESTIONS).value == "answered"
    assert ctx.store.values(q, V.kg("createdFact"), V.G_QUESTIONS)
    assert ctx.store.values(q, V.kg("usedFact"), V.G_QUESTIONS)
    assert ctx.store.value(q, V.kg("text"), V.G_QUESTIONS).value == QUESTION


def test_second_question_is_answered_graph_first(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    events(ctx)
    ctx.llm.log.clear()
    ans = answer_of(events(ctx, "How much does the Acme hosting contract cost?"))
    assert ans["status"] == "answered" and not ans.get("created_graph")
    assert "extract" not in ctx.llm.tasks() and "write_sparql" in ctx.llm.tasks()


def test_quote_check_drops_invented_quotes(make_ctx):
    ctx = make_ctx({"extract": extract_handler(quote="EUR 99,999 per year")}, relevance_floor=0.05)
    run_sync(ctx)
    evs = events(ctx)
    resolve = next(e for e in evs if e["type"] == "step" and e["stage"] == "resolve")
    assert "quote not found" in resolve["message"]
    facts = F.all_facts(ctx.store)
    assert not any(f.p == V.kg("annualCost") for f in facts)
    assert all(F.receipts_of(ctx.store, f.iri) for f in facts)  # nothing without a receipt


def test_no_data_when_below_relevance_floor(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.99)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What is the capital of Mars?"))
    assert ans["status"] == "no_data" and ans["text"] == NO_DATA_TEXT
    assert "extract" not in ctx.llm.tasks()
    q = ctx.store.quads(p=V.RDF_TYPE, o=F.iri(V.kg("Question")), g=V.G_QUESTIONS)[0].subject.value
    assert ctx.store.value(q, V.kg("outcome"), V.G_QUESTIONS).value == "no_data"


def test_retry_with_inserted_triples(make_ctx):
    calls = []

    def sparql(payload):
        calls.append("inserted_triples" in payload)
        if "inserted_triples" not in payload:
            return {"sparql": "SELECT ?x WHERE { ?x kg:nothingHere ?y }"}
        t = next(t for t in payload["inserted_triples"] if t.get("value"))
        return {"sparql": f"SELECT ?cost WHERE {{ <{t['s']}> <{t['p']}> ?cost }}"}

    ctx = make_ctx({"extract": extract_handler(), "write_sparql": sparql}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx))
    assert ans["status"] == "answered" and calls[-1] is True
    assert ans["rows"] == [{"cost": "50000"}]


def test_couldnt_answer_shows_extracted(make_ctx):
    ctx = make_ctx({"extract": extract_handler(), "write_sparql": {"sparql": None, "reason": "no matching terms"}.copy
                    and (lambda p: {"sparql": None, "reason": "no matching terms"})}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx))
    assert ans["status"] == "failed" and "Extracted for review" in ans["text"] and "annualCost" in ans["text"]


def test_review_queue_when_auto_accept_off(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05, auto_accept=False)
    run_sync(ctx)
    ans = answer_of(events(ctx))
    assert ans["status"] == "answered" and "Pending review" in ans["text"]
    run = V.run_from_graph_id(ans["created_graph"])
    assert ctx.store.review_status(run) == "pending"
    # pending facts are excluded from other answers
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?s kg:annualCost ?v }")
    assert res[2] == []
    assert "Acme hosting contract" not in {e["label"] for e in F.live_entities(ctx.store)}
    review.accept(ctx.store, run)
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?s kg:annualCost ?v }")
    assert len(res[2]) == 1
    assert ctx.store.value(V.kg("Contract"), V.kg("termStatus"), V.G_ONTOLOGY).value == "accepted"
    review.reject(ctx.store, run)
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?s kg:annualCost ?v }")
    assert res[2] == []


def test_query_time_conflict_between_files(make_ctx, kb):
    from .conftest import BUDGET_MD, write

    write(kb, "finance/budget.md", BUDGET_MD)

    def handler(payload):
        out = []
        ph = next(e["iri"] for e in payload["entities_in_chunks"] if e["label"] == "Project Phoenix")
        for c in payload["chunks"]:
            for quote, val in (("EUR 50,000 per year", "50000"), ("EUR 48,000 per year", "48000")):
                if quote in c["text"]:
                    out.append({"subject": "p", "property": {"name": "hostingCost", "kind": "datatype"},
                                "object": {"value": val, "datatype": "xsd:decimal"},
                                "receipts": [{"chunk": c["id"], "quote": quote}]})
        return {"answerable": True, "entities": [{"key": "p", "label": "Project Phoenix", "existing": ph}], "facts": out}

    ctx = make_ctx({"extract": handler}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What does cloud hosting for Project Phoenix cost per year?"))
    assert ans["status"] == "answered"
    values = {s["quote"] for s in ans["sources"]}
    assert values == {"EUR 50,000 per year", "EUR 48,000 per year"}  # both shown with sources
    facts = [f for f in F.all_facts(ctx.store, (V.LIVE,)) if f.p == V.kg("hostingCost")]
    assert len(facts) == 2 and F.conflicts_of(ctx.store, facts[0].iri) == [facts[1].iri]
