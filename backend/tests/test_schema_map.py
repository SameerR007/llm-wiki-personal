"""Class-level schema map, its cache, and the reachable section."""
from app.graph import facts as F
from app.graph import review
from app.graph import vocab as V
from app.graph.schema_map import THING, get_map, reachable_rows, reachable_section
from app.graph.store import iri, lit


def _run(ctx, review_status="accepted"):
    run = F.new_run_id("query")
    F.create_run(ctx.store, run, "query", review_status)
    return run


def _entity(ctx, run, label, *classes):
    e = V.entity_iri(label)
    quads = [(e, V.RDFS_LABEL, lit(label), V.g_enrich(run))]
    quads += [(e, V.RDF_TYPE, iri(V.kg(c)), V.g_enrich(run)) for c in classes]
    ctx.store.add_many(quads)
    return e


def _lines(ctx):
    return {r.line() for r in get_map(ctx.store)}


def test_rows_and_counts(ctx):
    run = _run(ctx)
    a1, a2 = _entity(ctx, run, "Deal A", "Contract"), _entity(ctx, run, "Deal B", "Contract", "Agreement")
    p = _entity(ctx, run, "Atlas", "Project")
    loose = _entity(ctx, run, "Loose thing")  # untyped
    F.add_fact(ctx.store, run, a1, V.kg("forProject"), iri(p))
    F.add_fact(ctx.store, run, a2, V.kg("forProject"), iri(p))
    F.add_fact(ctx.store, run, a1, V.kg("fee"), F.make_literal("2.40", "xsd:decimal"))
    F.add_fact(ctx.store, run, loose, V.kg("relatesTo"), iri(p))
    assert _lines(ctx) == {
        "Contract --forProject--> Project (2)",
        "Agreement --forProject--> Project (1)",  # several types: counted under each
        "Contract --fee--> value (1)",
        f"{THING} --relatesTo--> Project (1)",
    }


def test_cache_invalidation_and_rejected_facts(ctx):
    run = _run(ctx)
    a, p = _entity(ctx, run, "Deal A", "Contract"), _entity(ctx, run, "Atlas", "Project")
    F.add_fact(ctx.store, run, a, V.kg("forProject"), iri(p))
    first = get_map(ctx.store)
    assert get_map(ctx.store) is first  # cached while nothing changed
    v = ctx.store.version
    run2 = _run(ctx)
    F.add_fact(ctx.store, run2, a, V.kg("fee"), F.make_literal("3", "xsd:decimal"))
    assert ctx.store.version > v
    assert "Contract --fee--> value (1)" in _lines(ctx)
    review.reject(ctx.store, run2)  # rejected facts disappear
    assert _lines(ctx) == {"Contract --forProject--> Project (1)"}
    # stale facts too (retracted: the statement moves to the meta graph)
    fact = F.facts_about(ctx.store, a)[0]
    F.set_fact_status(ctx.store, fact, V.STALE)
    assert _lines(ctx) == set()


def test_pending_facts_only_for_their_run(ctx):
    run = _run(ctx, "pending")
    a, p = _entity(ctx, run, "Deal A", "Contract"), _entity(ctx, run, "Atlas", "Project")
    F.add_fact(ctx.store, run, a, V.kg("forProject"), iri(p), status=V.PENDING)
    assert get_map(ctx.store) == []
    assert [r.line() for r in get_map(ctx.store, (run,))] == ["Contract --forProject--> Project (1)"]


def test_reachable_section_multi_hop_both_directions(ctx):
    run = _run(ctx)
    org = _entity(ctx, run, "Bluewave", "Organization")
    deal = _entity(ctx, run, "Shipping agreement", "Contract")
    proj = _entity(ctx, run, "Atlas", "Project")
    person = _entity(ctx, run, "Maria", "Person")
    city = _entity(ctx, run, "Berlin", "Location")
    other = _entity(ctx, run, "Island", "Event")
    F.add_fact(ctx.store, run, deal, V.kg("forProject"), iri(proj))  # Project is the object
    F.add_fact(ctx.store, run, deal, V.kg("counterparty"), iri(org))
    F.add_fact(ctx.store, run, deal, V.kg("perParcelFee"), F.make_literal("2.4", "xsd:decimal"))
    F.add_fact(ctx.store, run, deal, V.kg("signedBy"), iri(person))
    F.add_fact(ctx.store, run, person, V.kg("basedIn"), iri(city))  # 3 hops from Project
    F.add_fact(ctx.store, run, other, V.kg("heldIn"), iri(other))  # not connected
    lines = reachable_section(ctx.store, [V.kg("Project")])
    assert lines[0] == "Contract --forProject--> Project (1)"  # nearest first
    assert set(lines) == {"Contract --forProject--> Project (1)", "Contract --counterparty--> Organization (1)",
                          "Contract --perParcelFee--> value (1)", "Contract --signedBy--> Person (1)",
                          "Person --basedIn--> Location (1)"}
    # bare names work as start classes
    assert set(reachable_section(ctx.store, ["Location"])) == set(lines)
    # over the limit: the question-matching row is kept together with the row that leads to it
    few = reachable_rows(ctx.store, ["Project"], "where is the signer based", limit=3)
    assert [r.line(False) for r in few][:1] == ["Contract --forProject--> Project"]
    assert "Person --basedIn--> Location" in {r.line(False) for r in few}
    assert "Contract --signedBy--> Person" in {r.line(False) for r in few}


def test_specific_class_wins_over_generic(ctx):
    run = _run(ctx)
    a = _entity(ctx, run, "Deal A", "Concept", "Contract")  # upgraded: generic kept + specific added
    b = _entity(ctx, run, "GDPR", "Concept")  # only generic: still counted
    p = _entity(ctx, run, "Atlas", "Project")
    F.add_fact(ctx.store, run, a, V.kg("forProject"), iri(p))
    F.add_fact(ctx.store, run, b, V.kg("appliesTo"), iri(p))
    assert _lines(ctx) == {"Contract --forProject--> Project (1)", "Concept --appliesTo--> Project (1)"}
    # a type from a pending run counts only for that run
    pend = _run(ctx, "pending")
    ctx.store.add(p, V.RDF_TYPE, iri(V.kg("Initiative")), V.g_enrich(pend))
    assert "Contract --forProject--> Project (1)" in _lines(ctx)
    assert "Contract --forProject--> Initiative (1)" in {r.line() for r in get_map(ctx.store, (pend,))}
