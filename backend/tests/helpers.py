from app.graph import facts as F
from app.graph import vocab as V
from app.ingest.recheck import chunks_of_file

COST = V.kg("annualCost")


def entity(ctx, label):
    for e in F.live_entities(ctx.store):
        if e["label"] == label:
            return e["iri"]
    raise AssertionError(f"no live entity {label}")


def chunk_with(ctx, rel_path, needle):
    for c in chunks_of_file(ctx, V.file_id(rel_path)):
        if needle in c["text"]:
            return c["iri"]
    raise AssertionError(f"no chunk with {needle!r} in {rel_path}")


def seed_fact(ctx, subject_label, value, rel_path, quote, prop=COST):
    """Insert a live fact with one receipt, as a query would."""
    run = F.new_run_id("query")
    F.create_run(ctx.store, run, "query", "accepted")
    ctx.store.add_many([(prop, V.RDF_TYPE, F.iri(V.OWL_DATATYPE_PROPERTY), V.G_ONTOLOGY),
                        (prop, V.RDFS_LABEL, F.lit("annualCost"), V.G_ONTOLOGY)])
    fact = F.add_fact(ctx.store, run, entity(ctx, subject_label), prop, F.make_literal(value, "xsd:decimal"))
    F.add_receipt(ctx.store, run, fact.iri, chunk_with(ctx, rel_path, quote), quote)
    return fact.iri


def recheck_says(value=None, quote=None):
    """Fake recheck: for every property, report `value` with `quote` from the chunk containing it."""
    def handler(payload):
        results = []
        for prop in payload["properties"]:
            chunk = next((c for c in payload["chunks"] if quote and quote in c["text"]), None)
            if value is None or chunk is None:
                results.append({"property": prop["iri"], "stated": False})
            else:
                results.append({"property": prop["iri"], "stated": True, "value": value, "chunk": chunk["id"], "quote": quote})
        return {"results": results}
    return handler


def live_values(ctx, subject_label, prop=COST):
    return sorted(F.norm_literal(f.o.value) for f in F.find_facts(ctx.store, entity(ctx, subject_label), prop))
