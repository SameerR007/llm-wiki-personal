from app.graph import facts as F
from app.graph import vocab as V
from app.ingest.sync import run_sync

from .conftest import BUDGET_MD, write
from .helpers import COST, entity, live_values, recheck_says, seed_fact


def test_new_file_same_value_adds_receipt(make_ctx, kb):
    ctx = make_ctx({"recheck": recheck_says("50000", "budgeted at EUR 50,000")})
    run_sync(ctx)
    fact = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    write(kb, "finance/budget.md", BUDGET_MD.replace("48,000", "50,000"))
    r = run_sync(ctx)
    assert r["receipts_added"] == 1 and r["facts_added"] == 0
    assert len(F.receipts_of(ctx.store, fact, (V.LIVE,))) == 2


def test_new_file_different_value_creates_conflict(make_ctx, kb):
    ctx = make_ctx({"recheck": recheck_says("48000", "budgeted at EUR 48,000")})
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    write(kb, "finance/budget.md", BUDGET_MD)
    r = run_sync(ctx)
    assert r["facts_added"] == 1 and r["conflicts"] == 1
    assert live_values(ctx, "Project Phoenix") == ["48000", "50000"]  # both live
    new = next(f for f in F.find_facts(ctx.store, entity(ctx, "Project Phoenix"), COST) if f.iri != old)
    assert new.iri in F.conflicts_of(ctx.store, old)
    assert ctx.store.status(old) == V.LIVE
    # the conflict link lands in a sync enrichment graph
    assert r["graph_id"].startswith("enrich/sync-")


def test_changed_file_supersedes_when_only_receipt(make_ctx, kb):
    ctx = make_ctx({"recheck": recheck_says("55000", "EUR 55,000 per year")})
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    p = kb / "vendors/acme_contract.md"
    p.write_text(p.read_text().replace("50,000", "55,000"))
    r = run_sync(ctx)
    assert r["superseded"] == 1
    assert ctx.store.status(old) == V.SUPERSEDED
    assert live_values(ctx, "Project Phoenix") == ["55000"]
    # superseded fact is retracted from the live data graphs
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?s kg:annualCost ?v }")
    assert {r["v"].value for r in res[2]} == {"55000"}
    # ...and its statement node (history) is out of chat's reach too
    _, res = ctx.store.live_query("SELECT ?v WHERE { ?st a rdf:Statement ; rdf:object ?v }")
    assert {r["v"].value for r in res[2]} == {"55000"}
    assert F.get_fact(ctx.store, old).o.value == "50000"  # but kept


def test_changed_file_conflicts_when_other_file_backs_old_value(make_ctx, kb):
    ctx = make_ctx()
    write(kb, "finance/budget.md", BUDGET_MD.replace("48,000", "50,000"))
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    from .helpers import chunk_with
    F.add_receipt(ctx.store, V.run_id_of(F.get_fact(ctx.store, old).graph), old,
                  chunk_with(ctx, "finance/budget.md", "EUR 50,000"), "budgeted at EUR 50,000")
    ctx.llm.scripts["recheck"] = recheck_says("55000", "EUR 55,000 per year")
    p = kb / "vendors/acme_contract.md"
    p.write_text(p.read_text().replace("50,000", "55,000"))
    r = run_sync(ctx)
    assert r["superseded"] == 0 and r["conflicts"] == 1
    assert ctx.store.status(old) == V.LIVE
    assert live_values(ctx, "Project Phoenix") == ["50000", "55000"]


def test_changed_file_value_gone_makes_receipt_stale(make_ctx, kb):
    ctx = make_ctx({"recheck": recheck_says(None)})
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    p = kb / "vendors/acme_contract.md"
    p.write_text(p.read_text().replace(" at EUR 50,000 per year", ""))
    r = run_sync(ctx)
    assert r["stale_receipts"] >= 1
    assert ctx.store.status(old) == V.STALE


def test_deleted_file_makes_its_only_facts_stale(ctx, kb):
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    (kb / "vendors/acme_contract.md").unlink()
    r = run_sync(ctx)
    assert r["stale_facts"] == 1 and ctx.store.status(old) == V.STALE
    assert ctx.store.status(V.kg("annualCost")) == V.UNUSED


def test_new_version_is_handled_like_changed(make_ctx, kb):
    ctx = make_ctx({"recheck": recheck_says("55000", "EUR 55,000 per year")})
    run_sync(ctx)
    old = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    p = kb / "vendors/acme_contract.md"
    text = p.read_text().replace("50,000", "55,000")
    p.unlink()
    write(kb, "vendors/acme_contract_2026.md", text)
    r = run_sync(ctx, {"vendors/acme_contract_2026.md": "vendors/acme_contract.md"})
    assert ctx.store.status(old) == V.SUPERSEDED and r["superseded"] == 1
    new_file = V.file_iri(V.file_id("vendors/acme_contract_2026.md"))
    assert ctx.store.value(new_file, V.kg("newVersionOf"), V.G_META) is not None
