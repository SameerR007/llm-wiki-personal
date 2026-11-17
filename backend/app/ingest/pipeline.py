"""Per-file ingest: source graph, cheap LLM pass, entity resolution, embeddings.

Similarity links are computed afterwards for the whole batch (see similarity.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ..graph import facts as F
from ..graph import vocab as V
from ..graph.store import iri, lit
from ..llm import heuristics as H
from ..llm import tasks
from ..parsers.base import ParsedDoc
from ..parsers.registry import parse
from ..state import AppContext
from .chunking import Chunk, chunk_doc
from .source import Item

BATCH_CHARS = 12000  # chunk text per mentions call

COLUMN_TYPES = [
    (("vendor", "supplier", "company", "client", "customer", "organization", "organisation", "partner"), "Organization"),
    (("project",), "Project"),
    (("owner", "person", "contact", "manager", "lead", "employee", "signed", "name"), "Person"),
    (("product",), "Product"),
    (("location", "city", "country", "office", "site"), "Location"),
    (("technology", "tool", "platform"), "Technology"),
]


@dataclass
class IngestResult:
    fid: str
    file_iri: str
    chunk_iris: list[str] = field(default_factory=list)
    mentioned: set[str] = field(default_factory=set)
    created_entities: list[str] = field(default_factory=list)
    llm_calls: int = 0


def ingest_file(ctx: AppContext, item: Item, data: bytes, content_hash: str) -> IngestResult:
    fid = V.file_id(item.path)
    doc = parse(item.path, data)
    chunks = chunk_doc(doc)
    result = IngestResult(fid=fid, file_iri=V.file_iri(fid))
    calls_before = ctx.llm.calls
    result.chunk_iris = [V.chunk_iri(fid, c.index) for c in chunks]

    write_source_graph(ctx, item, fid, doc, chunks, content_hash)
    summary, keywords, mentions = llm_pass(ctx, item.path, doc, chunks)
    write_ingest_graph(ctx, fid, summary, keywords, mentions, chunks, result)
    embed_file(ctx, fid, summary, chunks, result.chunk_iris)
    ctx.store.set_status(result.file_iri, V.LIVE)
    result.llm_calls = ctx.llm.calls - calls_before
    return result


# ---- source graph ---------------------------------------------------------------
def write_source_graph(ctx: AppContext, item: Item, fid: str, doc: ParsedDoc, chunks: list[Chunk], content_hash: str) -> None:
    store, g = ctx.store, V.g_source(fid)
    store.clear_graph(g)
    f = V.file_iri(fid)
    path = PurePosixPath(item.path)
    quads = [
        (f, V.RDF_TYPE, iri(V.kg("Document")), g),
        (f, V.RDFS_LABEL, lit(path.name), g),
        (f, V.kg("path"), lit(item.path), g),
        (f, V.kg("contentHash"), lit(content_hash), g),
        (f, V.kg("mimeType"), lit(doc.mime), g),
        (f, V.kg("size"), lit(item.size), g),
        (f, V.kg("modified"), lit(item.modified, V.XSD + "dateTime"), g),
        (f, V.kg("parser"), lit(doc.parser), g),
    ]
    for k, v in (doc.metadata or {}).items():
        quads.append((f, V.kg("meta_" + re.sub(r"\W", "_", str(k))), lit(str(v)), g))
    # folder chain
    parent = None
    parts = list(path.parts[:-1])
    for depth in range(len(parts) + 1):
        rel = "/".join(parts[:depth])
        folder = V.folder_iri(rel)
        quads += [
            (folder, V.RDF_TYPE, iri(V.kg("Folder")), g),
            (folder, V.RDFS_LABEL, lit(parts[depth - 1] if depth else "knowledge base"), g),
        ]
        if parent:
            quads += [(parent, V.kg("contains"), iri(folder), g), (folder, V.kg("inFolder"), iri(parent), g)]
        parent = folder
    quads += [(parent, V.kg("contains"), iri(f), g), (f, V.kg("inFolder"), iri(parent), g)]
    for c in chunks:
        ci = V.chunk_iri(fid, c.index)
        title = f"{path.name} #{c.index + 1}" + (f" {c.title}" if c.title else "")
        quads += [
            (f, V.kg("hasChunk"), iri(ci), g),
            (ci, V.RDF_TYPE, iri(V.kg("Chunk")), g),
            (ci, V.RDFS_LABEL, lit(title[:120]), g),
            (ci, V.kg("content"), lit(c.text), g),
            (ci, V.kg("chunkIndex"), lit(c.index), g),
            (ci, V.kg("startOffset"), lit(c.start), g),
            (ci, V.kg("endOffset"), lit(c.end), g),
            (ci, V.kg("sectionKind"), lit(c.kind), g),
        ]
        if c.title:
            quads.append((ci, V.kg("sectionTitle"), lit(c.title), g))
    store.add_many(quads)


# ---- cheap LLM pass -------------------------------------------------------------
def llm_pass(ctx: AppContext, path: str, doc: ParsedDoc, chunks: list[Chunk]):
    """Returns (summary, keywords, mentions {chunk_index: [entity dict]})."""
    seed = list(V.SEED_ENTITY_CLASSES)
    if not chunks:
        return (f"{PurePosixPath(path).name} ({doc.mime}); no text extracted.", [], {})
    batches = _batches(chunks)
    if doc.structured:
        # Structured files skip the LLM for mentions; the call only summarises.
        mentions = structured_mentions(doc, chunks)
        out = tasks.ingest_file(ctx.llm, path, [_payload_chunk(c) for c in batches[0]], seed, want_mentions=False)
        return out["summary"], out["keywords"], mentions
    out = tasks.ingest_file(ctx.llm, path, [_payload_chunk(c) for c in batches[0]], seed)
    raw = list(out["mentions"])
    for batch in batches[1:]:
        raw += tasks.mentions(ctx.llm, path, [_payload_chunk(c) for c in batch], seed)
    mentions: dict[int, list[dict]] = {}
    for m in raw:
        idx = _chunk_index(m["chunk"])
        if idx is not None and idx < len(chunks):
            mentions.setdefault(idx, []).extend(m["entities"])
    return out["summary"], out["keywords"], mentions


def _payload_chunk(c: Chunk) -> dict:
    return {"id": f"c{c.index}", "title": c.title, "text": c.text}


def _chunk_index(cid: str) -> int | None:
    m = re.search(r"(\d+)$", cid or "")
    return int(m.group(1)) if m else None


def _batches(chunks: list[Chunk]) -> list[list[Chunk]]:
    out, cur, size = [], [], 0
    for c in chunks:
        if cur and size + len(c.text) > BATCH_CHARS:
            out.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += len(c.text)
    if cur:
        out.append(cur)
    return out


def estimate_ingest_calls(doc: ParsedDoc, chunks: list[Chunk]) -> int:
    if not chunks:
        return 0
    return 1 if doc.structured else len(_batches(chunks))


def structured_mentions(doc: ParsedDoc, chunks: list[Chunk]) -> dict[int, list[dict]]:
    """Code: symbols + names in comments; spreadsheets: values in name-like columns."""
    by_section: dict[int, list[dict]] = {}
    for t in doc.tables:
        col_types = {}
        for n, h in enumerate(t.headers):
            low = h.lower()
            for keys, etype in COLUMN_TYPES:
                if any(k in low for k in keys):
                    col_types[n] = etype
                    break
        ents = []
        for row in t.rows:
            for n, etype in col_types.items():
                if n < len(row):
                    v = row[n].strip()
                    if v and re.search(r"[A-Za-z]", v) and not re.fullmatch(r"[\d.,\s€$%-]+", v):
                        ents.append({"name": v, "type": etype, "aliases": []})
        by_section.setdefault(t.section_index, []).extend(ents)
    for s in doc.symbols:
        if s["kind"] == "class":
            by_section.setdefault(s["section_index"], []).append({"name": s["name"], "type": "Concept", "aliases": []})
    out: dict[int, list[dict]] = {}
    for c in chunks:
        ents = list(by_section.get(c.section_index, []))
        if doc.symbols:  # code: also names in docstrings / comments
            ents += H.mentions_for_text(c.text)
        ents = [e for e in ents if e["name"].lower() in c.text.lower()]
        if ents:
            out[c.index] = ents
    return out


# ---- ingest graph & entity resolution --------------------------------------------
def write_ingest_graph(ctx: AppContext, fid: str, summary: str, keywords: list[str],
                       mentions: dict[int, list[dict]], chunks: list[Chunk], result: IngestResult) -> None:
    store, g = ctx.store, V.g_ingest(fid)
    f = V.file_iri(fid)
    quads = [(f, V.kg("summary"), lit(summary), g)] + [(f, V.kg("keyword"), lit(k), g) for k in keywords]

    unique: dict[str, dict] = {}
    for ents in mentions.values():
        for e in ents:
            unique.setdefault(e["name"].strip().lower(), e)
    # Resolve against live entities BEFORE clearing this file's old ingest graph, so a changed
    # file keeps the entities it already named.
    resolved = resolve_mentions(ctx, list(unique.values()))
    known = {t: (F.label_of(store, t), _existing_type(store, t)) for t in set(resolved.values()) if t}
    store.clear_graph(g)

    entity_info: dict[str, dict] = {}
    for key, e in unique.items():
        target = resolved.get(e["name"])
        if target is None:
            target = F.new_entity_iri(store, e["name"])
            result.created_entities.append(target)
            label = e["name"]
            etype = e["type"]
        else:
            label, etype = known[target]
        info = entity_info.setdefault(target, {"label": label, "type": etype, "aliases": set()})
        for alias in [e["name"], *e.get("aliases", [])]:
            if alias and alias.lower() != info["label"].lower():
                info["aliases"].add(alias)
        unique[key]["iri"] = target

    for target, info in entity_info.items():
        etype = info["type"] or "Concept"
        quads += [
            (target, V.RDF_TYPE, iri(V.kg(etype) if ":" not in etype else etype), g),
            (target, V.RDFS_LABEL, lit(info["label"]), g),
        ]
        quads += [(target, V.SKOS_ALT, lit(a), g) for a in sorted(info["aliases"])]

    for idx, ents in mentions.items():
        ci = V.chunk_iri(fid, idx)
        for e in ents:
            target = unique[e["name"].strip().lower()]["iri"]
            quads.append((ci, V.kg("mentions"), iri(target), g))
            result.mentioned.add(target)
    store.add_many(quads)


def _existing_type(store, entity: str) -> str | None:
    for q in store.quads(s=entity, p=V.RDF_TYPE):
        if q.object.value.startswith(V.KG):
            return q.object.value
    return None


def resolve_mentions(ctx: AppContext, mentions: list[dict]) -> dict[str, str | None]:
    """One LLM check of all mentions against all live entity labels."""
    if not mentions:
        return {}
    entities = F.live_entities(ctx.store)
    payload_entities = [{"iri": e["iri"], "label": e["label"], "aliases": e["aliases"], "type": e["type"]} for e in entities]
    return tasks.resolve(ctx.llm, [{"name": m["name"], "type": m["type"]} for m in mentions], payload_entities)


# ---- embeddings -------------------------------------------------------------------
def embed_file(ctx: AppContext, fid: str, summary: str, chunks: list[Chunk], chunk_iris: list[str]) -> None:
    ctx.vectors.delete(ctx.vectors.find(lambda m: m.get("file_id") == fid))
    texts = [c.text for c in chunks] + ([summary] if summary else [])
    if not texts:
        return
    vecs = ctx.embedder.embed(texts)
    ids = list(chunk_iris) + ([V.file_iri(fid)] if summary else [])
    metas = [{"kind": "chunk", "file_id": fid} for _ in chunks] + ([{"kind": "file", "file_id": fid}] if summary else [])
    ctx.vectors.upsert(ids, vecs, metas)
