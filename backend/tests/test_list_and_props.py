"""List questions also search the files; extraction is offered the properties already in use."""
from app.agent.extraction import lookup_properties
from app.graph import facts as F
from app.graph import vocab as V
from app.graph.ontology import live_classes
from app.ingest.sync import run_sync

from .conftest import BUDGET_MD, write
from .test_query import QUESTION, answer_of, events, extract_handler


def _entity(ctx, label):
    return next(e for e in F.live_entities(ctx.store) if e["label"] == label)


def test_properties_offered_from_matched_entity_and_class(make_ctx):
    ctx = make_ctx({"extract": extract_handler()}, relevance_floor=0.05)
    run_sync(ctx)
    assert answer_of(events(ctx, QUESTION))["status"] == "answered"
    acme = _entity(ctx, "Acme Corp")
    # Acme is only the OBJECT of `supplier`: incoming facts count too
    props = {p["label"]: p for p in lookup_properties(ctx, "anything", [acme])}
    assert "supplier" in props and props["supplier"]["used_as"] == ["Contract --supplier--> Organization"]
    assert props["supplier"]["example"] == "Acme hosting contract --supplier--> Acme Corp"
    # a matched class brings every property its members use
    contract = next(c for c in live_classes(ctx.store) if c["label"] == "Contract")
    by_class = {p["label"] for p in lookup_properties(ctx, "anything", [], classes=[contract])}
    assert {"supplier", "annualCost"} <= by_class


def test_list_question_adds_items_from_files(make_ctx, kb):
    write(kb, "finance/budget.md", BUDGET_MD)
    calls, offered = [], []

    def extract(payload):
        calls.append(1)
        if len(calls) == 1:
            return extract_handler()(payload)
        offered.extend(p["label"] for p in payload["existing_properties"])
        chunk = next(c["id"] for c in payload["chunks"] if "budgeted at EUR 48,000" in c["text"])
        ph = next(e["iri"] for e in payload["entities_in_chunks"] if e["label"] == "Project Phoenix")
        acme = next(e["iri"] for e in payload["entities_in_chunks"] if e["label"] == "Acme Corp")
        return {"answerable": True, "entities": [{"key": "p", "label": "Project Phoenix", "existing": ph}],
                "facts": [{"subject": "p", "property": {"iri": V.kg("supplier")}, "object": {"iri": acme},
                           "receipts": [{"chunk": chunk, "quote": "Project Phoenix cloud hosting from Acme Corp"}]}]}

    def sparql(payload):
        acme = next(i for i in payload["matched_entities"] if i.endswith("/acme_corp"))
        return {"sparql": f"SELECT ?item WHERE {{ ?item kg:supplier <{acme}> }}"}

    ctx = make_ctx({"extract": extract}, relevance_floor=0.05)
    run_sync(ctx)
    assert answer_of(events(ctx, QUESTION))["status"] == "answered"  # graph now knows 1 item

    ctx.llm.scripts.update({
        "query_terms": lambda p: {"names": ["Acme Corp"], "type_words": [], "list_question": True},
        "match": lambda p: {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Acme Corp"], "classes": []},
        "write_sparql": sparql,
    })
    evs = events(ctx, "What does Acme Corp supply?")
    ans = answer_of(evs)
    steps = [e["message"] for e in evs if e["type"] == "step"]
    assert any("also searching your files" in m for m in steps), steps
    assert ans["status"] == "answered", ans
    assert len(ans["rows"]) == 2  # the contract from the graph + Project Phoenix from the budget file
    assert {s["quote"] for s in ans["sources"]} == {"Acme Corp will provide cloud hosting",
                                                     "Project Phoenix cloud hosting from Acme Corp"}
    assert "supplier" in offered  # extraction was told the property already exists


def test_list_question_falls_back_to_graph_when_files_add_nothing(make_ctx):
    calls = []

    def extract(payload):
        calls.append(1)
        if len(calls) == 1:
            return extract_handler()(payload)
        return {"answerable": False, "reason": "nothing more", "entities": [], "facts": []}

    def sparql(payload):
        acme = next(i for i in payload["matched_entities"] if i.endswith("/acme_corp"))
        return {"sparql": f"SELECT ?item WHERE {{ ?item kg:supplier <{acme}> }}"}

    ctx = make_ctx({"extract": extract}, relevance_floor=0.05)
    run_sync(ctx)
    answer_of(events(ctx, QUESTION))
    ctx.llm.scripts.update({
        "query_terms": lambda p: {"names": ["Acme Corp"], "type_words": [], "list_question": True},
        "match": lambda p: {"entities": [e["iri"] for e in p["entities"] if e["label"] == "Acme Corp"], "classes": []},
        "write_sparql": sparql,
    })
    ans = answer_of(events(ctx, "What does Acme Corp supply?"))
    assert ans["status"] == "answered" and len(ans["rows"]) == 1


def test_new_property_name_resolved_to_existing(make_ctx):
    """The model invents `provider`; the property check maps it to the existing `supplier`."""
    calls, seen = [], []

    def extract(payload):
        calls.append(1)
        out = extract_handler()(payload)
        if len(calls) == 2:
            out["facts"][1]["property"] = {"name": "provider", "kind": "object"}
        return out

    def resolve_props(payload):
        seen.append(payload)
        sup = next(p["iri"] for p in payload["existing_properties"] if p["label"] == "supplier")
        return {"matches": [{"name": "provider", "iri": sup}]}

    ctx = make_ctx({"extract": extract, "resolve_properties": resolve_props}, relevance_floor=0.05)
    run_sync(ctx)
    answer_of(events(ctx, QUESTION))
    ctx.llm.scripts["match"] = lambda p: {"entities": [], "classes": []}  # force the file search
    evs = events(ctx, QUESTION)
    assert seen and seen[-1]["new_properties"][0]["name"] == "provider"
    assert any("provider -> supplier" in e.get("message", "") for e in evs if e["type"] == "step")
    assert not ctx.store.quads(s=V.kg("provider"))  # no new term created


def test_vague_property_replaced_by_the_specific_one_in_use(make_ctx):
    """A second extraction links contract -> Acme with `relatedTo`; the map already has exactly one
    specific Contract -> Organization property (`supplier`), so the fact is stored under that."""
    calls = []

    def extract(payload):
        calls.append(1)
        out = extract_handler()(payload)
        if len(calls) == 2:
            contract = next(e["iri"] for e in F.live_entities(ctx.store) if e["label"] == "Acme hosting contract")
            out["entities"][0] = {"key": "k", "label": "Acme hosting contract", "existing": contract}
            out["facts"] = [dict(out["facts"][1], property={"name": "relatedTo", "kind": "object"})]
        return out

    ctx = make_ctx({"extract": extract}, relevance_floor=0.05)
    run_sync(ctx)
    answer_of(events(ctx, QUESTION))
    ctx.llm.scripts["match"] = lambda p: {"entities": [], "classes": []}  # force the file search
    evs = events(ctx, QUESTION)
    assert any("relatedTo -> supplier" in e.get("message", "") for e in evs if e["type"] == "step")
    assert not [f for f in F.all_facts(ctx.store, (V.LIVE,)) if f.p == V.kg("relatedTo")]


def test_vague_property_with_a_value_is_never_swapped(make_ctx):
    """`relatedTo 50000` must not become some unrelated datatype property of the same class."""
    calls = []

    def extract(payload):
        calls.append(1)
        out = extract_handler()(payload)
        if len(calls) == 2:
            contract = next(e["iri"] for e in F.live_entities(ctx.store) if e["label"] == "Acme hosting contract")
            out["entities"][0] = {"key": "k", "label": "Acme hosting contract", "existing": contract}
            out["facts"] = [dict(out["facts"][0], property={"name": "relatedTo", "kind": "datatype"})]
        return out

    ctx = make_ctx({"extract": extract}, relevance_floor=0.05)
    run_sync(ctx)
    answer_of(events(ctx, QUESTION))
    ctx.llm.scripts["match"] = lambda p: {"entities": [], "classes": []}
    evs = events(ctx, QUESTION)
    assert not any("relatedTo -> annualCost" in e.get("message", "") for e in evs if e["type"] == "step")
