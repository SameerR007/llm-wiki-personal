"""Class drift: classes are offered with examples, resolved before creation, generic types are upgraded,
and table rows become one entity each."""
import inspect

from app.agent.extraction import Extractor, quote_check, value_check
from app.graph import facts as F
from app.graph import vocab as V
from app.graph.ontology import live_classes
from app.ingest.recheck import chunks_of_file
from app.ingest.sync import run_sync
from app.llm import tasks

from .conftest import write

HOSTING_MD = """# Hosting Services Contract

## Terms

The Hosting Services Contract between Acme Corp and Project Phoenix runs until 2027.
"""

SHIPPING_MD = """# Shipping Services Agreement

## Terms

The Shipping Services Agreement with Bluewave Logistics costs EUR 12,000 per year.
"""

BUDGET_CSV = """Project,Vendor,Item,Amount,Owner
Project Phoenix,Acme Corp,Cloud hosting,48000,Maria Lopez
Project Phoenix,Acme Corp,Kubernetes training,6000,Tom Becker
"""

CONTRACT = V.term_iri("Contract")


def _chunks(ctx, rel):
    fid = V.file_id(rel)
    return [{"iri": c["iri"], "file": V.file_iri(fid), "text": c["text"], "score": 1.0} for c in chunks_of_file(ctx, fid)]


def _extract(ctx, rel, question="q"):
    return Extractor(ctx, question, "http://kg.local/resource/question/test", _chunks(ctx, rel)).run()


def _ent(ctx, label):
    return next(e for e in F.live_entities(ctx.store) if e["label"] == label)


def _types(ctx, entity):
    return {q.object.value for q in ctx.store.quads(s=entity, p=V.RDF_TYPE)}


def _hosting(payload):
    c = payload["chunks"][-1]["id"]
    return {"answerable": True,
            "entities": [{"key": "h", "label": "Hosting Services Contract",
                          "class": {"choice": "new", "label": "Contract", "description": "A signed agreement"}}],
            "facts": [{"subject": "h", "property": {"name": "endYear", "kind": "datatype"},
                       "object": {"value": "2027", "datatype": "xsd:integer"},
                       "receipts": [{"chunk": c, "quote": "runs until 2027"}]}]}


def _shipping(cls, existing=None):
    def handler(payload):
        c = payload["chunks"][-1]["id"]
        ent = {"key": "s", "label": "Shipping Services Agreement", "class": cls}
        if existing:
            ent["existing"] = existing(payload)
        return {"answerable": True, "entities": [ent],
                "facts": [{"subject": "s", "property": {"name": "annualCost", "kind": "datatype"},
                           "object": {"value": "12000", "datatype": "xsd:decimal"},
                           "receipts": [{"chunk": c, "quote": "costs EUR 12,000 per year"}]}]}
    return handler


def _setup(make_ctx, kb, scripts):
    write(kb, "contracts/hosting.md", HOSTING_MD)
    write(kb, "contracts/shipping.md", SHIPPING_MD)
    ctx = make_ctx(scripts)
    run_sync(ctx)
    return ctx


def test_classes_offered_with_examples(make_ctx, kb):
    seen = []
    ctx = _setup(make_ctx, kb, {"extract": _hosting})
    _extract(ctx, "contracts/hosting.md")

    def spy(payload):
        seen.append(payload["classes"])
        return {"answerable": False, "reason": "spy", "entities": [], "facts": []}
    ctx.llm.scripts["extract"] = spy
    _extract(ctx, "contracts/shipping.md")
    by_label = {c["label"]: c for c in seen[0]}
    assert by_label["Contract"]["examples"] == ["Hosting Services Contract"]
    assert by_label["Contract"]["description"] == "A signed agreement"
    assert by_label["Entity"].get("generic") is True
    src = inspect.getsource(tasks.extract)
    assert "an 'agreement' is a Contract" in src and "SAME KIND of thing" in src and "generic 'Entity'" in src


def test_resolve_classes_reuses_existing_class(make_ctx, kb):
    asked = []

    def resolve_classes(payload):
        asked.append(payload)
        contract = next(c["iri"] for c in payload["existing_classes"] if c["label"] == "Contract")
        return {"matches": [{"label": "Agreement", "iri": contract}]}

    ctx = _setup(make_ctx, kb, {"resolve_classes": resolve_classes})
    ctx.llm.scripts["extract"] = _hosting
    _extract(ctx, "contracts/hosting.md")
    ctx.llm.scripts["extract"] = _shipping({"choice": "new", "label": "Agreement", "description": "An agreement"})
    res = _extract(ctx, "contracts/shipping.md")
    ship = _ent(ctx, "Shipping Services Agreement")["iri"]
    assert CONTRACT in _types(ctx, ship)
    assert not ctx.store.quads(s=V.term_iri("Agreement"))  # no new class term
    assert res.reused_classes == ["Agreement -> Contract"]
    assert V.term_iri("Agreement") not in res.new_terms
    new = asked[-1]["new_classes"][0]
    assert new == {"label": "Agreement", "description": "An agreement", "example": "Shipping Services Agreement"}
    contract = next(c for c in asked[-1]["existing_classes"] if c["label"] == "Contract")
    assert contract["examples"] == ["Hosting Services Contract"]
    assert not any(c["label"] == "Entity" for c in asked[-1]["existing_classes"])


def test_resolve_classes_bad_answers_are_ignored(make_ctx, kb):
    for bad in ({}, {"matches": "nope"}, {"matches": [None, {"label": "Agreement", "iri": "http://x/NotAClass"},
                                                       {"label": "Other", "iri": CONTRACT}, {"iri": CONTRACT}]}):
        ctx = _setup(make_ctx, kb, {"resolve_classes": [bad]})
        ctx.llm.scripts["extract"] = _hosting
        _extract(ctx, "contracts/hosting.md")
        ctx.llm.scripts["extract"] = _shipping({"choice": "new", "label": "Agreement"})
        res = _extract(ctx, "contracts/shipping.md")
        ship = _ent(ctx, "Shipping Services Agreement")["iri"]
        assert V.term_iri("Agreement") in _types(ctx, ship), bad
        assert res.reused_classes == []
    # the offline provider has no resolve_classes handler: {} -> nothing matched
    assert tasks.resolve_classes(ctx.llm.__class__.__mro__[1](), [{"label": "X"}],
                                 [{"iri": CONTRACT, "label": "Contract", "description": "", "examples": []}]) == {"X": None}
    assert tasks.resolve_classes(ctx.llm, [], []) == {}


def test_generic_type_is_upgraded(make_ctx, kb):
    ctx = _setup(make_ctx, kb, {})
    ctx.llm.scripts["extract"] = _hosting
    _extract(ctx, "contracts/hosting.md")
    # an earlier run stored the agreement with the generic class (the last resort)
    ctx.llm.scripts["extract"] = _shipping({"choice": "existing", "label": "Entity"})
    _extract(ctx, "contracts/shipping.md")
    ship = _ent(ctx, "Shipping Services Agreement")["iri"]
    old = _types(ctx, ship)
    assert old and old <= {V.kg("Entity"), V.kg("Concept")}  # offline ingest already typed it generically
    # a later extraction names it as an existing entity with a specific class
    ctx.llm.scripts["extract"] = _shipping({"choice": "existing", "iri": CONTRACT}, existing=lambda p: ship)
    res = _extract(ctx, "contracts/shipping.md")
    assert _types(ctx, ship) == old | {CONTRACT}  # append-only
    assert ctx.store.quads(s=ship, p=V.RDF_TYPE, o=F.iri(CONTRACT), g=V.g_enrich(res.run_id))
    assert res.upgraded_types == [f"Shipping Services Agreement: {V.local_name(next(iter(old)))} -> Contract"]
    assert _ent(ctx, "Shipping Services Agreement")["type"] == "Contract"
    # a specific type is never changed again
    ctx.llm.scripts["extract"] = _shipping({"choice": "existing", "label": "Organization"}, existing=lambda p: ship)
    assert _extract(ctx, "contracts/shipping.md").upgraded_types == []
    assert V.kg("Organization") not in _types(ctx, ship)


def test_ingest_concept_entity_is_upgraded(make_ctx, kb):
    ctx = _setup(make_ctx, kb, {})
    ship = _ent(ctx, "Shipping Services Agreement")
    # ingest's fallback type when the mention extraction gives no usable type is Concept
    ctx.store.remove_pattern(s=ship["iri"], p=V.RDF_TYPE)
    ctx.store.add(ship["iri"], V.RDF_TYPE, F.iri(V.kg("Concept")), V.g_ingest(V.file_id("contracts/shipping.md")))
    ctx.llm.scripts["extract"] = _hosting
    _extract(ctx, "contracts/hosting.md")
    ctx.llm.scripts["extract"] = _shipping({"choice": "existing", "label": "Contract"}, existing=lambda p: ship["iri"])
    res = _extract(ctx, "contracts/shipping.md")
    assert CONTRACT in _types(ctx, ship["iri"]) and res.upgraded_types


def test_table_rows_become_entities(make_ctx, kb):
    write(kb, "finance/budget.csv", BUDGET_CSV)
    ctx = make_ctx({})
    run_sync(ctx)
    chunks = _chunks(ctx, "finance/budget.csv")
    text = chunks[0]["text"]
    row = "Project Phoenix | Acme Corp | Kubernetes training | 6000 | Tom Becker"
    assert row in text

    def extract(payload):
        c = payload["chunks"][0]["id"]
        ph = next(e["iri"] for e in payload["entities_in_chunks"] if e["label"] == "Project Phoenix")
        line = {"choice": "new", "label": "Budget Line", "description": "One line of a budget"}
        facts = []
        for key, item, amount, owner in (("r1", "Cloud hosting", "48000", "Maria Lopez"),
                                         ("r2", "Kubernetes training", "6000", "Tom Becker")):
            quote = f"Project Phoenix|Acme Corp | {item} | {amount} | {owner}"  # spacing differs from the chunk
            facts += [
                {"subject": key, "property": {"name": "amount", "kind": "datatype"},
                 "object": {"value": amount, "datatype": "xsd:decimal"}, "receipts": [{"chunk": c, "quote": quote}]},
                {"subject": key, "property": {"name": "forProject", "kind": "object"},
                 "object": {"iri": ph}, "receipts": [{"chunk": c, "quote": quote}]},
            ]
        return {"answerable": True, "entities": [
            {"key": "r1", "label": "Project Phoenix – Cloud hosting", "class": line},
            {"key": "r2", "label": "Project Phoenix – Kubernetes training", "class": line},
            {"key": "bad", "label": "Project Phoenix – Office rent", "class": line},  # not a row: dropped
        ], "facts": facts}

    ctx.llm.scripts["extract"] = extract
    res = Extractor(ctx, "What is budgeted for Phoenix?", "http://kg.local/resource/question/t", chunks).run()
    assert len(res.new_entities) == 2, res.dropped
    assert any("Office rent" in d for d in res.dropped)
    training = _ent(ctx, "Project Phoenix – Kubernetes training")
    assert training["type"] == "BudgetLine"
    amounts = {f.o.value for f in F.find_facts(ctx.store, training["iri"], V.term_iri("amount"))}
    assert amounts == {"6000"}
    assert len(res.created_facts) == 4
    # value check: the number must be written in the row
    assert value_check(F.make_literal("6000", "xsd:decimal"), row)
    assert not value_check(F.make_literal("54000", "xsd:decimal"), row)
    assert quote_check("Project Phoenix |Acme Corp|Kubernetes training", text)
    # nothing was compressed onto the project itself
    ph = _ent(ctx, "Project Phoenix")["iri"]
    assert not F.find_facts(ctx.store, ph, V.term_iri("amount"))
