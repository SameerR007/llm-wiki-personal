from app.graph import facts as F
from app.graph import vocab as V
from app.ingest.sync import preview, run_sync

from .conftest import BUDGET_MD, write


def test_initial_sync_builds_layers(ctx):
    p = preview(ctx)
    assert {n["path"] for n in p["new"]} == {"vendors/acme_contract.md", "notes/team.md"}
    assert p["changed"] == [] and p["deleted"] == [] and p["unchanged"] == 0
    r = run_sync(ctx)
    assert set(r["new"]) == {"vendors/acme_contract.md", "notes/team.md"}
    labels = {e["label"] for e in F.live_entities(ctx.store)}
    assert {"Acme Corp", "Project Phoenix", "Maria Lopez", "Priya Nair"} <= labels
    fid = V.file_id("vendors/acme_contract.md")
    assert ctx.store.value(V.file_iri(fid), V.kg("summary"), V.g_ingest(fid)) is not None
    assert len(ctx.vectors) > 0
    p = preview(ctx)
    assert p["unchanged"] == 2 and not p["new"]


def test_changed_and_deleted_files(ctx, kb):
    run_sync(ctx)
    (kb / "vendors/acme_contract.md").write_text((kb / "vendors/acme_contract.md").read_text() + "\nExtra line.\n")
    (kb / "notes/team.md").unlink()
    p = preview(ctx)
    assert p["changed"] == ["vendors/acme_contract.md"] and p["deleted"] == ["notes/team.md"]
    r = run_sync(ctx)
    assert r["changed"] == ["vendors/acme_contract.md"]
    notes = V.file_iri(V.file_id("notes/team.md"))
    assert ctx.store.status(notes) == V.REMOVED
    # entities only mentioned in the deleted file are orphaned; others stay live
    statuses = ctx.store.statuses()
    orphaned = {F.label_of(ctx.store, e) for e, s in statuses.items() if s == V.ORPHANED}
    assert "Priya Nair" in orphaned
    assert "Acme Corp" in {e["label"] for e in F.live_entities(ctx.store)}
    # removed file's graphs are not read by chat
    assert V.g_source(V.file_id("notes/team.md")) not in ctx.store.live_data_graphs()


def test_reappearing_entity_is_created_fresh(ctx, kb):
    run_sync(ctx)
    old = next(e["iri"] for e in F.live_entities(ctx.store) if e["label"] == "Priya Nair")
    (kb / "notes/team.md").unlink()
    run_sync(ctx)
    write(kb, "notes/team2.md", "# Notes\n\nPriya Nair joined the Berlin office again this year.\n")
    run_sync(ctx)
    new = next(e["iri"] for e in F.live_entities(ctx.store) if e["label"] == "Priya Nair")
    assert new != old and ctx.store.status(old) == V.ORPHANED


def test_preview_suggests_predecessor_and_estimates(make_ctx, kb):
    ctx = make_ctx()
    run_sync(ctx)
    text = (kb / "vendors/acme_contract.md").read_text()
    (kb / "vendors/acme_contract.md").unlink()
    write(kb, "vendors/acme_contract_v2.md", text)
    p = preview(ctx)
    new = {n["path"]: n["suggested_predecessors"] for n in p["new"]}
    assert new["vendors/acme_contract_v2.md"][0] == "vendors/acme_contract.md"
    assert p["estimated_llm_calls"] == 0  # offline provider: free


def test_similarity_links_respect_threshold_and_same_file(make_ctx, kb):
    write(kb, "finance/budget.md", BUDGET_MD)
    ctx = make_ctx(similarity_threshold=0.2)
    r = run_sync(ctx)
    assert r["similarity_links"] > 0
    for q in ctx.store.quads(p=V.kg("possiblyRelatedTo")):
        assert F.chunk_file_id(q.subject.value) != F.chunk_file_id(q.object.value)
    ctx2 = make_ctx(similarity_threshold=0.99)
    assert run_sync(ctx2)["similarity_links"] == 0
