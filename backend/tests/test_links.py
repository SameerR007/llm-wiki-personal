"""New facts must connect back to what the question names; otherwise one link extraction runs."""
from app.graph import facts as F
from app.graph import vocab as V
from app.ingest.sync import run_sync

from .conftest import write
from .test_query import answer_of, events

NOTES = "# Atlas rollout\n\n## Owner\n\nPriya Nair owns the rollout of Project Atlas and reports to Maria Lopez.\n"
SENTENCE = "Priya Nair owns the rollout of Project Atlas and reports to Maria Lopez."
Q = "Who does the owner of the Project Atlas rollout report to?"


def _ent(ctx, label):
    return next(e["iri"] for e in F.live_entities(ctx.store) if e["label"] == label)


def _ctx(make_ctx, kb, links, with_owns=False):
    calls = {"links": []}

    def extract(p):
        chunk = next(c["id"] for c in p["chunks"] if SENTENCE in c["text"])
        facts = [{"subject": "p", "property": {"name": "reportsTo", "kind": "object"}, "object": {"entity": "m"},
                  "receipts": [{"chunk": chunk, "quote": SENTENCE}]}]
        if with_owns:
            facts.append({"subject": "p", "property": {"name": "owns", "kind": "object"},
                          "object": {"iri": _ent(ctx, "Project Atlas")}, "receipts": [{"chunk": chunk, "quote": SENTENCE}]})
        return {"answerable": True,
                "entities": [{"key": "p", "label": "Priya Nair", "existing": _ent(ctx, "Priya Nair")},
                             {"key": "m", "label": "Maria Lopez", "existing": _ent(ctx, "Maria Lopez")}],
                "facts": facts}

    def extract_links(p):
        calls["links"].append(p)
        return links(p)

    def sparql(p):
        atlas = _ent(ctx, "Project Atlas")
        return {"route": "Project <-owns- Person -reportsTo-> Person",
                "sparql": f"SELECT ?boss WHERE {{ ?p kg:owns <{atlas}> . ?p kg:reportsTo ?boss }}"}

    write(kb, "projects/atlas_owner.md", NOTES)
    ctx = make_ctx({
        "query_terms": lambda p: {"names": ["Project Atlas"], "type_words": [], "list_question": False},
        "match": lambda p: {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Project Atlas"], "classes": []},
        "extract": extract, "extract_links": extract_links, "write_sparql": sparql,
    }, relevance_floor=0.05)
    run_sync(ctx)
    return ctx, calls


def test_missing_link_is_extracted_and_the_answer_found(make_ctx, kb):
    def links(p):
        chunk = next(c["id"] for c in p["chunks"] if SENTENCE in c["text"])
        priya = next(u["iri"] for u in p["unlinked_entities"] if u["label"] == "Priya Nair")
        atlas = next(e["iri"] for e in p["question_entities"] if e["label"] == "Project Atlas")
        return {"entities": [{"key": "p", "label": "Priya Nair", "existing": priya}],
                "facts": [{"subject": "p", "property": {"name": "owns", "kind": "object"}, "object": {"iri": atlas},
                           "receipts": [{"chunk": chunk, "quote": SENTENCE}]}]}

    ctx, calls = _ctx(make_ctx, kb, links)
    evs = events(ctx, Q)
    ans = answer_of(evs)
    steps = [e["message"] for e in evs if e["type"] == "step"]
    assert len(calls["links"]) == 1
    assert [u["label"] for u in calls["links"][0]["unlinked_entities"]] == ["Priya Nair"]
    assert any(m.startswith("Linked the new facts to Project Atlas: Priya Nair -owns-> Project Atlas") for m in steps), steps
    assert ans["status"] == "answered", ans
    owns = [f for f in F.all_facts(ctx.store, (V.LIVE,)) if f.p == V.kg("owns")]
    assert len(owns) == 1 and owns[0].o.value == _ent(ctx, "Project Atlas")
    # next time the graph answers on its own: no extraction
    ctx.llm.scripts["extract"] = lambda p: (_ for _ in ()).throw(AssertionError("should not read files"))
    assert answer_of(events(ctx, Q))["status"] == "answered"


def test_no_link_in_text_is_reported_not_invented(make_ctx, kb):
    ctx, calls = _ctx(make_ctx, kb, lambda p: {"entities": [], "facts": []})
    evs = events(ctx, Q)
    steps = [e["message"] for e in evs if e["type"] == "step"]
    assert len(calls["links"]) == 1
    assert any(m.startswith("Not connected to Project Atlas") and "Priya Nair" in m for m in steps), steps
    assert not [f for f in F.all_facts(ctx.store, (V.LIVE,)) if f.p == V.kg("owns")]


def test_no_link_extraction_when_already_connected(make_ctx, kb):
    ctx, calls = _ctx(make_ctx, kb, lambda p: {"entities": [], "facts": []}, with_owns=True)
    assert answer_of(events(ctx, Q))["status"] == "answered"
    assert calls["links"] == []
