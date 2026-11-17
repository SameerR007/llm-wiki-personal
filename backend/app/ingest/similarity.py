"""Chunk-to-chunk similarity links (kg:possiblyRelatedTo), vectors only, no LLM.

For each chunk of a new/changed file, every chunk in *other* live files at or above
SIMILARITY_THRESHOLD is linked, with no fixed count. Same-file links only when
SAME_FILE_LINKS is on (with SAME_FILE_THRESHOLD).

Each link is the asserted triple `a kg:possiblyRelatedTo b` (a < b) plus a link node
res:sim/<hash> carrying the score, both in the similarity graph. Links of changed or
deleted files are retracted (triple removed, link node marked stale/removed).
"""
from __future__ import annotations

from ..graph import vocab as V
from ..graph.store import iri, lit
from ..state import AppContext

REL = V.kg("possiblyRelatedTo")


def retract_links_for_file(ctx: AppContext, fid: str, status: str = V.STALE) -> int:
    store, g = ctx.store, V.G_SIMILARITY
    prefix = V.RES + f"chunk/{fid}-"
    n = 0
    for q in store.quads(p=REL, g=g):
        a, b = q.subject.value, q.object.value
        if a.startswith(prefix) or b.startswith(prefix):
            store.remove_quad(q)
            store.set_status(V.sim_iri(a, b), status)
            n += 1
    return n


def link_files(ctx: AppContext, fids: list[str], live_fids: set[str]) -> list[dict]:
    """Compute links for the chunks of `fids`. Returns the created links as dicts."""
    s = ctx.settings
    store, g = ctx.store, V.G_SIMILARITY
    created: dict[tuple[str, str], dict] = {}
    for fid in fids:
        for cid in ctx.vectors.find(lambda m, fid=fid: m.get("kind") == "chunk" and m.get("file_id") == fid):
            got = ctx.vectors.get(cid)
            if got is None:
                continue
            vec, _ = got
            threshold = min(s.similarity_threshold, s.same_file_threshold) if s.same_file_links else s.similarity_threshold
            for other, score, meta in ctx.vectors.search(vec, threshold=threshold):
                if other == cid or meta.get("kind") != "chunk" or meta.get("file_id") not in live_fids:
                    continue
                same = meta.get("file_id") == fid
                if same and (not s.same_file_links or score < s.same_file_threshold):
                    continue
                if not same and score < s.similarity_threshold:
                    continue
                a, b = sorted((cid, other))
                node = V.sim_iri(a, b)
                store.add(a, REL, iri(b), g)
                store.set_value(node, V.RDF_TYPE, iri(V.kg("SimilarityLink")), g)
                store.set_value(node, V.kg("linkSource"), iri(a), g)
                store.set_value(node, V.kg("linkTarget"), iri(b), g)
                store.set_value(node, V.kg("score"), lit(round(score, 4)), g)
                store.set_value(node, V.kg("sameFile"), lit(same), g)
                if store.status(node) != V.LIVE:
                    store.set_status(node, V.LIVE)
                created[(a, b)] = {"source": a, "target": b, "score": round(score, 4)}
    return list(created.values())
