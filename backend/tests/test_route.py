"""Graph-first route planning: answers that sit on a neighbouring entity, class-filter-free
queries, and the neighbour exploration fallback. Offline: every LLM step is scripted."""
from app.agent.query import drop_class_filters
from app.graph import facts as F
from app.graph import vocab as V
from app.graph.store import iri, lit
from app.ingest.sync import run_sync

from .conftest import write
from .helpers import chunk_with
from .test_query import answer_of, events

AGREEMENT_MD = """# Shipping services agreement

## Fees

The shipping services agreement covers project atlas. The per-parcel fee is EUR 2.40.
"""
Q = "What is the per-parcel fee for Project Atlas?"
FOR_QUOTE = "The shipping services agreement covers project atlas."
FEE_QUOTE = "The per-parcel fee is EUR 2.40."
FOR_P, FEE_P = V.kg("forProject"), V.kg("perParcelFee")


def _graph(make_ctx, kb, scripts):
    """Project <-forProject- Contract -perParcelFee-> 2.40, each fact with its receipt."""
    write(kb, "contracts/shipping.md", AGREEMENT_MD)
    ctx = make_ctx(scripts, relevance_floor=0.05)
    run_sync(ctx)
    run = F.new_run_id("query")
    F.create_run(ctx.store, run, "query", "accepted")
    g = V.g_enrich(run)
    proj, deal = V.entity_iri("Atlas Program X"), V.entity_iri("Shipping Deal X")
    ctx.store.add_many([
        (proj, V.RDFS_LABEL, lit("Atlas Program X"), g), (proj, V.RDF_TYPE, iri(V.kg("Project")), g),
        (deal, V.RDFS_LABEL, lit("Shipping Deal X"), g), (deal, V.RDF_TYPE, iri(V.kg("Contract")), g),
        (FOR_P, V.RDF_TYPE, iri(V.OWL_OBJECT_PROPERTY), V.G_ONTOLOGY), (FOR_P, V.RDFS_LABEL, lit("forProject"), V.G_ONTOLOGY),
        (FEE_P, V.RDF_TYPE, iri(V.OWL_DATATYPE_PROPERTY), V.G_ONTOLOGY), (FEE_P, V.RDFS_LABEL, lit("perParcelFee"), V.G_ONTOLOGY),
    ])
    chunk = chunk_with(ctx, "contracts/shipping.md", "per-parcel")
    f1 = F.add_fact(ctx.store, run, deal, FOR_P, iri(proj))
    F.add_receipt(ctx.store, run, f1.iri, chunk, FOR_QUOTE)
    f2 = F.add_fact(ctx.store, run, deal, FEE_P, F.make_literal("2.40", "xsd:decimal"))
    F.add_receipt(ctx.store, run, f2.iri, chunk, FEE_QUOTE)
    return ctx, proj, deal


def _base_scripts(seen):
    return {
        "query_terms": lambda p: {"names": ["Project Atlas"], "type_words": ["fee"], "list_question": False},
        "match": lambda p: {"entities": [V.entity_iri("Atlas Program X")], "classes": []},
        "extract": lambda p: seen.append("extract") or {"answerable": False, "reason": "x", "entities": [], "facts": []},
    }


def _route_query(proj, class_filter=""):
    return (f"SELECT ?fee WHERE {{ ?c {class_filter} kg:forProject <{proj}> . ?c kg:perParcelFee ?fee }}")


def test_two_hop_answer_from_graph_with_sources(make_ctx, kb):
    seen, payloads = [], []

    def sparql(p):
        payloads.append(p)
        return {"route": "Project <-forProject- Contract -perParcelFee-> value",
                "sparql": _route_query(p["matched_entities"][0])}

    ctx, proj, deal = _graph(make_ctx, kb, {**_base_scripts(seen), "write_sparql": sparql})
    evs = events(ctx, Q)
    ans = answer_of(evs)
    assert ans["status"] == "answered", ans
    assert "extract" not in seen and "extract" not in ctx.llm.tasks()  # no file fallback
    assert [F.norm_literal(r["fee"]) for r in ans["rows"]] == ["2.4"]
    # both facts on the route are used, with their receipts, though only ?fee was selected
    assert {s["quote"] for s in ans["sources"]} == {FOR_QUOTE, FEE_QUOTE}
    assert len(ans["used_facts"]) == 2
    # the prompt got the anchor's incoming fact and the reachable schema map
    p = payloads[0]
    assert "Contract --forProject--> Project (1)" in p["schema_map"]
    assert "Contract --perParcelFee--> value (1)" in p["schema_map"]
    assert p["start_classes"] == ["Project"]
    assert any(d.get("s") == deal and d.get("p") == FOR_P for d in p["description"])
    steps = [e["message"] for e in evs if e["type"] == "step"]
    assert "Planned route: Project <-forProject- Contract -perParcelFee-> value" in steps


def test_class_filter_is_dropped_when_it_loses_rows(make_ctx, kb):
    seen = []
    ctx, proj, _ = _graph(make_ctx, kb, {
        **_base_scripts(seen),
        # wrong class: the contract is typed Contract, not Agreement
        "write_sparql": lambda p: {"route": "r", "sparql": _route_query(p["matched_entities"][0], "a kg:Agreement ;")},
    })
    evs = events(ctx, Q)
    ans = answer_of(evs)
    assert ans["status"] == "answered", ans
    assert "extract" not in seen
    assert any("dropped it" in e["message"] for e in evs if e["type"] == "step")
    q = "SELECT ?c WHERE { ?c a kg:Contract . ?c kg:forProject ?p }"
    assert "kg:Contract" not in drop_class_filters(q)
    assert drop_class_filters("SELECT ?c WHERE { ?c a kg:Contract }") is None  # nothing else constrains ?c
    assert "kg:Contract" not in drop_class_filters("SELECT ?c WHERE { ?c kg:forProject ?p ; a kg:Contract . }")


def test_exploration_finds_the_route_when_the_plan_fails(make_ctx, kb):
    seen, explore_payloads = [], []

    def explore(p):
        explore_payloads.append(p)
        # one round shows two levels: the contracts pointing at the project AND the contracts' own links
        assert any("perParcelFee" in g["line"] for g in p["neighbourhood"])
        return {"route": "Project <-forProject- Contract -perParcelFee-> value",
                "sparql": _route_query(p["matched_entities"][0]), "expand": []}

    ctx, proj, deal = _graph(make_ctx, kb, {
        **_base_scripts(seen),
        "write_sparql": lambda p: {"route": "Project -fee-> value",
                                   "sparql": f"SELECT ?fee WHERE {{ <{p['matched_entities'][0]}> kg:fee ?fee }}"},
        "explore_route": explore,
    })
    evs = events(ctx, Q)
    ans = answer_of(evs)
    assert ans["status"] == "answered", ans
    assert "extract" not in seen and len(explore_payloads) == 1  # one round
    first = explore_payloads[0]
    assert first["tried_queries"][0]["result"] == "no rows"
    line = next(g["line"] for g in first["neighbourhood"] if g["direction"] == "in")
    assert line == "Atlas Program X (Project) <-forProject- 1 Contract"
    assert {s["quote"] for s in ans["sources"]} == {FOR_QUOTE, FEE_QUOTE}
    steps = [e["message"] for e in evs if e["type"] == "step"]
    assert any(m.startswith("Exploring (round 1)") for m in steps)
    assert any(m.startswith("Explored route: Project <-forProject- Contract") for m in steps)


def test_exploration_budget_then_files(make_ctx, kb):
    """Exploration that finds nothing stops after its one round and the file fallback runs unchanged."""
    seen, rounds = [], []

    def explore(p):
        rounds.append(p["round"])
        groups = [g["id"] for g in p["neighbourhood"]]
        return {"route": None, "sparql": "SELECT ?x WHERE { ?x kg:nothing ?y }", "expand": groups}

    ctx, _, _ = _graph(make_ctx, kb, {
        **_base_scripts(seen),
        "write_sparql": lambda p: {"route": None, "sparql": "SELECT ?x WHERE { ?x kg:nothing ?y }"},
        "explore_route": explore,
    })
    ans = answer_of(events(ctx, Q))
    assert rounds == [1]
    assert "extract" in seen and ans["status"] == "no_data"
