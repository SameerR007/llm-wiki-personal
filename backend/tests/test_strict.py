"""Strict "not found": off-topic text, inferred values and non-answers never become answers."""
import pyoxigraph as ox

from app.agent.extraction import value_check
from app.agent.query import NO_DATA_TEXT
from app.graph import facts as F
from app.graph import vocab as V
from app.ingest.sync import run_sync

from .test_query import QUESTION, answer_of, events, extract_handler


def _runs(ctx):
    return [r for r in F.runs(ctx.store) if r["kind"] == "query"]


def test_unanswerable_chunks_store_nothing(make_ctx):
    ctx = make_ctx({"extract": lambda p: {"answerable": False, "reason": "chunks are about Acme, not Deloitte",
                                          "entities": [], "facts": []}}, relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "What does Deloitte charge us?"))
    assert ans["status"] == "no_data" and ans["text"] == NO_DATA_TEXT
    assert "Deloitte" in ans["reason"]
    assert _runs(ctx) == []


def test_missing_answerable_flag_counts_as_not_answerable(make_ctx):
    def handler(p):
        out = extract_handler()(p)
        out.pop("answerable")
        return out

    ctx = make_ctx({"extract": handler}, relevance_floor=0.05)
    run_sync(ctx)
    assert answer_of(events(ctx))["status"] == "no_data"
    assert _runs(ctx) == []


def test_answer_gate_rejects_facts_that_do_not_answer(make_ctx):
    ctx = make_ctx({"extract": extract_handler(),
                    "answer": lambda p: {"answers_question": False, "text": "These rows are about something else."}},
                   relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, QUESTION))
    assert ans["status"] == "no_data" and ans["text"] == NO_DATA_TEXT
    runs = _runs(ctx)
    assert len(runs) == 1 and runs[0]["review_status"] == "rejected"
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?s kg:annualCost ?v }")
    assert res[2] == []  # the off-topic facts are no longer live


def _num(v):
    return ox.Literal(v, datatype=ox.NamedNode("http://www.w3.org/2001/XMLSchema#decimal"))


def test_value_must_be_written_in_quote():
    assert value_check(_num("50000"), "at EUR 50,000 per year")
    assert value_check(_num("48000"), "budget: 48.000 EUR")
    assert value_check(_num("1.5"), "a 1,5 % fee")
    assert value_check(_num("3"), "three engineers")
    assert value_check(_num("2000000"), "EUR 2 million")
    # a count worked out from a list of names is not stated
    assert not value_check(_num("3"), "Priya Nair, Tom Becker, and Jonas Weber from Bluewave Logistics.")
    assert not value_check(_num("98000"), "EUR 50,000 and EUR 48,000")
    # non-numeric literals and entities are not checked here
    assert value_check(ox.Literal("Acme"), "anything")
    assert value_check(ox.NamedNode(V.RES + "ent/x"), "anything")


def test_sources_found_when_object_is_fixed_in_query(make_ctx):
    """`?c kg:supplier <acme>`: Acme is in the query, not the rows; its fact still counts as used."""
    def sparql(payload):
        acme = next(i for i in payload["matched_entities"] + [t.get("o", "") for t in payload.get("inserted_triples") or []]
                    if i.endswith("/acme_corp"))
        return {"sparql": f"SELECT ?c WHERE {{ ?c kg:supplier <{acme}> }}"}

    ctx = make_ctx({"extract": extract_handler(), "write_sparql": sparql,
                    "match": lambda p: {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Acme Corp"],
                                        "classes": []}},
                   relevance_floor=0.05)
    run_sync(ctx)
    ans = answer_of(events(ctx, "Which contracts is Acme Corp the supplier of?"))
    assert ans["status"] == "answered", ans
    assert {s["quote"] for s in ans["sources"]} == {"Acme Corp will provide cloud hosting"}


def test_light_effort_for_simple_tasks():
    from app.llm.openai_provider import OpenAIProvider

    class FakeClient:
        def __init__(self):
            self.sent = []
            self.chat = self
            self.completions = self

        def create(self, **kw):
            self.sent.append(kw.get("reasoning_effort"))

            class R:
                choices = [type("C", (), {"message": type("M", (), {"content": "{}"})()})()]
            return R()

    p = OpenAIProvider("http://x", "k", "m", reasoning_effort="high", light_effort="low")
    fake = FakeClient()
    p.client = lambda: fake
    p.complete([{"role": "user", "content": "q"}], None, task="match", payload={})
    p.complete([{"role": "user", "content": "q"}], None, task="extract", payload={})
    assert fake.sent == ["low", "high"]
    p2 = OpenAIProvider("http://x", "k", "m", reasoning_effort="high", light_effort="")
    p2.client = lambda: fake
    p2.complete([{"role": "user", "content": "q"}], None, task="match", payload={})
    assert fake.sent[-1] == "high"


def test_queries_that_compute_values_are_rejected():
    from app.agent.query import computes_values
    assert computes_values("SELECT ?fee WHERE { ?c kg:perParcelFee ?fee }") == ""
    assert computes_values("SELECT ?x WHERE { ?x kg:p2/kg:q <http://kg.local/resource/ent/a-1> }") == ""
    assert computes_values("SELECT ?x WHERE { ?x kg:label \"3 / 4 - 5\" }") == ""
    assert computes_values("SELECT ((?total / 3) AS ?perYear) WHERE { ?c kg:total ?total }") == "arithmetic"
    assert computes_values("SELECT (SUM(?v) AS ?s) WHERE { ?c kg:amount ?v }") == "SUM()"
    assert computes_values("SELECT (COUNT(?c) AS ?n) WHERE { ?c kg:signedBy ?p }") == "COUNT()"
