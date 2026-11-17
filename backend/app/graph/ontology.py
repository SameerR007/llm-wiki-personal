"""Seed ontology and term helpers (classes and properties)."""
from __future__ import annotations

from . import vocab as V
from .store import GraphStore, iri, lit

SEED_CLASSES = {
    "Source": ("Any source item", None),
    "Folder": ("A folder in the knowledge base", "Source"),
    "Document": ("A file in the knowledge base", "Source"),
    "Chunk": ("A section of a document", None),
    "Entity": ("A specific, named thing that can appear in several files", None),
    "Person": ("A named person", "Entity"),
    "Organization": ("A company, team or institution", "Entity"),
    "Project": ("A named project or initiative", "Entity"),
    "Product": ("A named product or service offering", "Entity"),
    "Technology": ("A named technology, tool or platform", "Entity"),
    "Event": ("A named event or meeting", "Entity"),
    "Location": ("A named place", "Entity"),
    "Concept": ("A named concept, standard or regulation (e.g. GDPR)", "Entity"),
    "Question": ("A question asked in chat", None),
    "Receipt": ("The quote and chunk that back one fact", None),
}

SEED_PROPERTIES = {
    "contains": ("object", "Folder contains folder or file"),
    "inFolder": ("object", "File or folder is inside a folder"),
    "hasChunk": ("object", "Document has a chunk"),
    "content": ("datatype", "Full text of a chunk"),
    "summary": ("datatype", "Summary of a file"),
    "contentHash": ("datatype", "SHA-256 of the file bytes"),
    "mentions": ("object", "Chunk mentions an entity"),
    "possiblyRelatedTo": ("object", "Chunk is similar to another chunk"),
    "triggeredBy": ("object", "Enrichment graph was triggered by a question"),
    "usedFact": ("object", "Question used this fact to answer"),
    "conflictsWith": ("object", "Fact conflicts with another fact"),
    "newVersionOf": ("object", "File is a new version of another file"),
}


def seed_ontology(store: GraphStore) -> None:
    """Write the core ontology once (idempotent)."""
    g = V.G_ONTOLOGY
    if store.value(V.kg("Entity"), V.RDF_TYPE, g) is not None:
        return
    quads = []
    for name, (comment, parent) in SEED_CLASSES.items():
        c = V.kg(name)
        quads += [
            (c, V.RDF_TYPE, iri(V.OWL_CLASS), g),
            (c, V.RDFS_LABEL, lit(name), g),
            (c, V.RDFS_COMMENT, lit(comment), g),
            (c, V.kg("termStatus"), lit("core"), g),
        ]
        if parent:
            quads.append((c, V.RDFS_SUBCLASS, iri(V.kg(parent)), g))
    for name, (kind, comment) in SEED_PROPERTIES.items():
        p = V.kg(name)
        t = V.OWL_OBJECT_PROPERTY if kind == "object" else V.OWL_DATATYPE_PROPERTY
        quads += [
            (p, V.RDF_TYPE, iri(t), g),
            (p, V.RDFS_LABEL, lit(name), g),
            (p, V.RDFS_COMMENT, lit(comment), g),
            (p, V.kg("termStatus"), lit("core"), g),
        ]
    store.add_many(quads)


def is_core(store: GraphStore, term: str) -> bool:
    v = store.value(term, V.kg("termStatus"), V.G_ONTOLOGY)
    return v is not None and v.value == "core"


def live_classes(store: GraphStore) -> list[dict]:
    """Entity classes usable for typing (core seed entity classes + live non-core classes)."""
    rows = store.select(
        """SELECT ?c ?label ?comment ?parent WHERE {
             ?c a owl:Class .
             OPTIONAL { ?c rdfs:label ?label }
             OPTIONAL { ?c rdfs:comment ?comment }
             OPTIONAL { ?c rdfs:subClassOf ?parent }
           }"""
    )
    skip = {V.kg(n) for n in ("Source", "Folder", "Document", "Chunk", "Question", "Receipt")}
    out: dict[str, dict] = {}
    for r in rows:
        c = r["c"].value
        if c in skip or not store.is_live(c):
            continue
        out.setdefault(
            c,
            {
                "iri": c,
                "label": r["label"].value if r["label"] else V.local_name(c),
                "description": r["comment"].value if r["comment"] else "",
                "parent": r["parent"].value if r["parent"] else None,
            },
        )
    return list(out.values())


OWL_THING = "http://www.w3.org/2002/07/owl#Thing"
# Fallback classes that say nothing about what kind of thing an entity is. An entity typed only
# with these may get a specific class added later (append-only).
GENERIC_CLASSES = frozenset({V.kg("Entity"), V.kg("Concept"), V.kg("Thing"), OWL_THING})


def is_generic_class(c: str | None) -> bool:
    return c is None or c in GENERIC_CLASSES


def class_examples(store: GraphStore, k: int = 3) -> dict[str, list[str]]:
    """Up to k labels of live member entities per class (direct rdf:type), sorted for stability."""
    rows = store.select(
        f"""SELECT DISTINCT ?c ?e ?label WHERE {{
              ?e a ?c ; rdfs:label ?label .
              FILTER(STRSTARTS(STR(?e), "{V.RES}ent/"))
            }}"""
    )
    statuses = store.statuses()
    seen: dict[str, dict[str, str]] = {}
    for r in rows:
        e = r["e"].value
        if statuses.get(e, V.LIVE) != V.LIVE:
            continue
        seen.setdefault(r["c"].value, {}).setdefault(e, r["label"].value)
    return {c: sorted(m.values())[:k] for c, m in seen.items()}


def live_properties(store: GraphStore) -> list[dict]:
    """Non-structural properties that are live (for term lookup)."""
    rows = store.select(
        """SELECT ?p ?t ?label ?comment WHERE {
             VALUES ?t { owl:ObjectProperty owl:DatatypeProperty }
             ?p a ?t .
             OPTIONAL { ?p rdfs:label ?label }
             OPTIONAL { ?p rdfs:comment ?comment }
           }"""
    )
    out: dict[str, dict] = {}
    for r in rows:
        p = r["p"].value
        if p in V.STRUCTURAL_PREDICATES or is_core(store, p) or not store.is_live(p):
            continue
        out.setdefault(
            p,
            {
                "iri": p,
                "label": r["label"].value if r["label"] else V.local_name(p),
                "description": r["comment"].value if r["comment"] else "",
                "kind": "object" if r["t"].value == V.OWL_OBJECT_PROPERTY else "datatype",
            },
        )
    return list(out.values())
