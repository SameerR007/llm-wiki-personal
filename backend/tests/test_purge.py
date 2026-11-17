from app.graph import facts as F
from app.graph import purge as P
from app.graph import vocab as V
from app.ingest.sync import run_sync

from .helpers import seed_fact


def test_purge_preview_backup_and_delete(ctx, kb, tmp_path):
    run_sync(ctx)
    fact = seed_fact(ctx, "Project Phoenix", "50000", "vendors/acme_contract.md", "EUR 50,000 per year")
    (kb / "notes/team.md").unlink()
    (kb / "vendors/acme_contract.md").unlink()
    run_sync(ctx)
    counts = P.preview(ctx.store)["counts"]
    assert counts["removed"] == 2 and counts["stale"] >= 2 and counts["orphaned"] >= 3 and counts["unused"] == 1
    # cutoff before everything happened -> nothing to purge
    assert sum(P.preview(ctx.store, "2000-01-01T00:00:00Z")["counts"].values()) == 0
    out = P.purge(ctx.store, tmp_path / "backups", backup=True, vectors=ctx.vectors)
    assert out["deleted"]["removed"] == 2
    assert (tmp_path / "backups").exists() and out["backup_path"].endswith(".trig")
    assert open(out["backup_path"]).read().count("acme_contract") > 0
    assert sum(P.preview(ctx.store)["counts"].values()) == 0
    assert F.get_fact(ctx.store, fact) is None
    assert V.g_source(V.file_id("notes/team.md")) not in ctx.store.graphs()
    assert not ctx.store.quads(s=V.file_iri(V.file_id("notes/team.md")))
