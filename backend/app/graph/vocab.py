"""Namespaces, IRI builders, named graphs and status values."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import quote

KG = "http://kg.local/ontology#"
RES = "http://kg.local/resource/"
GRAPH = "http://kg.local/graph/"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
XSD = "http://www.w3.org/2001/XMLSchema#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
PROV = "http://www.w3.org/ns/prov#"

PREFIXES = {
    "kg": KG,
    "res": RES,
    "rdf": RDF,
    "rdfs": RDFS,
    "owl": OWL,
    "xsd": XSD,
    "skos": SKOS,
    "prov": PROV,
}
SPARQL_PREFIXES = "\n".join(f"PREFIX {k}: <{v}>" for k, v in PREFIXES.items()) + "\n"

# ---- common terms ------------------------------------------------------
RDF_TYPE = RDF + "type"
RDF_STATEMENT = RDF + "Statement"
RDF_SUBJECT = RDF + "subject"
RDF_PREDICATE = RDF + "predicate"
RDF_OBJECT = RDF + "object"
RDFS_LABEL = RDFS + "label"
RDFS_COMMENT = RDFS + "comment"
RDFS_SUBCLASS = RDFS + "subClassOf"
SKOS_ALT = SKOS + "altLabel"
OWL_CLASS = OWL + "Class"
OWL_OBJECT_PROPERTY = OWL + "ObjectProperty"
OWL_DATATYPE_PROPERTY = OWL + "DatatypeProperty"
PROV_DERIVED = PROV + "wasDerivedFrom"


def kg(name: str) -> str:
    return KG + name


# Statuses (see docs/IMPLEMENTATION.md)
LIVE = "live"
STALE = "stale"
SUPERSEDED = "superseded"
REMOVED = "removed"
ORPHANED = "orphaned"
UNUSED = "unused"
REJECTED = "rejected"
PENDING = "pending"
HIDDEN_STATUSES = (STALE, SUPERSEDED, REMOVED, ORPHANED, UNUSED, REJECTED)
ALL_STATUSES = (LIVE,) + HIDDEN_STATUSES + (PENDING,)

# Seed entity classes (ingest mentions are limited to these).
SEED_ENTITY_CLASSES = (
    "Person",
    "Organization",
    "Project",
    "Product",
    "Technology",
    "Event",
    "Location",
    "Concept",
)

# Structural predicates that are never "facts".
STRUCTURAL_PREDICATES = {
    RDF_TYPE,
    RDFS_LABEL,
    SKOS_ALT,
    RDFS_COMMENT,
    kg("contains"),
    kg("inFolder"),
    kg("hasChunk"),
    kg("content"),
    kg("summary"),
    kg("contentHash"),
    kg("mentions"),
    kg("possiblyRelatedTo"),
    kg("path"),
    kg("keyword"),
}


# ---- slugs and IRIs ----------------------------------------------------
def slug(text: str, max_len: int = 80) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text.strip().lower()).strip("_")
    return (s or "x")[:max_len]


def file_id(rel_path: str) -> str:
    """Stable, IRI-safe id for a file path (e.g. 'vendors/acme.pdf' -> 'vendors__acme.pdf')."""
    parts = [re.sub(r"[^A-Za-z0-9._-]+", "_", p) for p in rel_path.split("/")]
    return "__".join(parts)


def short_hash(*parts: str, n: int = 12) -> str:
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:n]


def folder_iri(rel_path: str) -> str:
    return RES + "folder/" + quote(rel_path or "root", safe="/._-")


def file_iri(fid: str) -> str:
    return RES + "file/" + fid


def chunk_iri(fid: str, index: int) -> str:
    return RES + f"chunk/{fid}-{index}"


def entity_iri(label: str, suffix: str = "") -> str:
    return RES + "ent/" + slug(label) + suffix


def question_iri(qid: str) -> str:
    return RES + "question/" + qid


def stmt_iri(sid: str) -> str:
    return RES + "stmt/" + sid


def run_iri(run_id: str) -> str:
    return RES + "run/" + run_id


def sim_iri(a: str, b: str) -> str:
    return RES + "sim/" + short_hash(a, b, n=16)


def term_iri(name: str) -> str:
    return KG + name


# ---- named graphs ------------------------------------------------------
G_ONTOLOGY = GRAPH + "ontology"
G_SIMILARITY = GRAPH + "similarity"
G_QUESTIONS = GRAPH + "questions"
G_META = GRAPH + "meta"


def g_source(fid: str) -> str:
    return GRAPH + "source/" + fid


def g_ingest(fid: str) -> str:
    return GRAPH + "ingest/" + fid


def g_enrich(run_id: str) -> str:
    return GRAPH + "enrich/" + run_id


def graph_short(iri: str) -> str:
    """'http://kg.local/graph/source/x' -> 'source/x'."""
    return iri[len(GRAPH):] if iri.startswith(GRAPH) else iri


def run_id_of(graph: str) -> str | None:
    s = graph_short(graph)
    return s[len("enrich/"):] if s.startswith("enrich/") else None


def local_name(iri: str) -> str:
    for sep in ("#", "/"):
        if sep in iri:
            iri = iri.rsplit(sep, 1)[1]
    return iri


def camel(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name)
    if not words:
        return "related"
    first, rest = words[0], words[1:]
    out = first[0].lower() + first[1:] + "".join(w[0].upper() + w[1:] for w in rest)
    if out[0].isdigit():
        out = "p" + out
    return out


def pascal(name: str) -> str:
    c = camel(name)
    return c[0].upper() + c[1:]


def run_from_graph_id(graph_id: str) -> str:
    """Accept 'enrich/<run>', a full graph IRI, or a bare run id; return the run id."""
    g = graph_short(graph_id)
    return g[len("enrich/"):] if g.startswith("enrich/") else g


def graph_id_of_run(run_id: str | None) -> str | None:
    return f"enrich/{run_id}" if run_id else None
