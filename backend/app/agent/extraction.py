"""Embedding fallback retrieval + query-time extraction into enrich/<run-id>."""
from __future__ import annotations

import re
from contextlib import nullcontext
from dataclasses import dataclass, field

import numpy as np
import pyoxigraph as ox

from ..graph import facts as F
from ..graph import schema_map
from ..graph import vocab as V
from ..graph.ontology import class_examples, is_generic_class, live_classes, live_properties
from ..graph.store import iri, lit
from ..llm import heuristics as H
from ..llm import tasks
from ..state import AppContext


# ---- retrieval --------------------------------------------------------------------
@dataclass
class Retrieval:
    seeds: list[tuple[str, float]] = field(default_factory=list)
    chunks: list[dict] = field(default_factory=list)  # {iri, file, text, score}
    dropped_below_floor: int = 0


LIST_MAX_CHUNKS = 24
# Properties that say nothing about the relation; replaced by a specific one when the map has exactly one.
VAGUE_PROPERTIES = {"relatedto", "associatedwith", "linkedto", "about", "hasrelation", "related", "relation",
                    "connectedto", "relatesto"}


def retrieve(ctx: AppContext, question: str, list_question: bool = False, qv=None) -> Retrieval:
    """Seed chunks above the relevance floor, then the best chunks of their files.

    A list question searches wider (twice the seeds, so items in more files are found)."""
    s = ctx.settings
    n_seeds = s.seed_chunks * 2 if list_question else s.seed_chunks
    statuses = ctx.store.statuses()

    def live_chunk(m):
        return m.get("kind") == "chunk" and statuses.get(V.file_iri(m.get("file_id", "")), V.LIVE) == V.LIVE

    if qv is None:
        qv = ctx.embedder.embed_one(question)
    raw = ctx.vectors.search(qv, k=n_seeds, where=live_chunk)
    out = Retrieval()
    for cid, score, meta in raw:
        if score >= s.relevance_floor:
            out.seeds.append((cid, score))
        else:
            out.dropped_below_floor += 1
    if not out.seeds:
        return out
    seen: dict[str, float] = {}
    files = []
    for cid, _ in out.seeds:
        fid = ctx.vectors.get(cid)[1]["file_id"]
        if fid not in files:
            files.append(fid)
    for fid in files:
        for cid, score, _ in ctx.vectors.search(qv, k=s.chunks_per_file,
                                                where=lambda m, fid=fid: m.get("kind") == "chunk" and m.get("file_id") == fid):
            seen.setdefault(cid, score)
    picked = sorted(seen.items(), key=lambda kv: -kv[1])
    if list_question:
        # keep every seed, then the best of the rest
        seed_ids = {c for c, _ in out.seeds}
        picked = [kv for kv in picked if kv[0] in seed_ids] + [kv for kv in picked if kv[0] not in seed_ids]
        picked = picked[:max(LIST_MAX_CHUNKS, len(seed_ids))]
    for cid, score in picked:
        text = ctx.store.value(cid, V.kg("content"))
        out.chunks.append({"iri": cid, "file": V.file_iri(F.chunk_file_id(cid)), "text": text.value if text else "", "score": round(score, 4)})
    return out


# ---- term lookup --------------------------------------------------------------------
def entities_in_chunks(ctx: AppContext, chunk_iris: list[str]) -> list[dict]:
    live = {e["iri"]: e for e in F.live_entities(ctx.store)}
    found: dict[str, dict] = {}
    for c in chunk_iris:
        for q in ctx.store.quads(s=c, p=V.kg("mentions")):
            e = q.object.value
            if e in live:
                found[e] = live[e]
    return list(found.values())


def lookup_properties(ctx: AppContext, question: str, entities: list[dict], k: int = 10,
                      classes: list[dict] | None = None, max_props: int = 40) -> list[dict]:
    """Properties the graph already uses around the question, so extraction reuses them.

    Uses the class-level schema map (live facts only, cached on the store's change counter):
    1. Start classes = the classes of the focus entities (the matched entities plus the entities in
       the chunks), plus the matched classes.
    2. Every property in the map section reachable from them (both directions, nearest first),
       with its map lines as 'used_as' ("Contract --signedBy--> Person") and one example fact
       (one touching a focus entity when there is one).
    3. Then the existing properties whose name is closest to the question.
    """
    from ..graph.schema_map import classes_of, reachable_rows

    store = ctx.store
    props = {p["iri"]: p for p in live_properties(store)}
    focus = {e["iri"] for e in entities if e.get("iri")}
    start: list[str] = []
    for e in sorted(focus):
        start += classes_of(store, e)
    start += [c["iri"] for c in classes or []]
    start = list(dict.fromkeys(start))
    rows = reachable_rows(store, start, question, limit=max(60, max_props * 3)) if start else []
    usage: dict[str, dict] = {}
    for r in rows:
        if r.p not in props:
            continue
        u = usage.setdefault(r.p, {"lines": [], "count": 0})
        u["lines"].append(r.line(with_count=False))
        u["count"] += r.count
    graphs = store.live_data_graphs() if usage else []

    def example(p_iri: str) -> str | None:
        """One live example fact, preferably touching a focus entity (one small query per property)."""
        res = store.select(
            f"""SELECT ?s ?o WHERE {{ GRAPH ?g {{ ?st a rdf:Statement ; rdf:subject ?s ; rdf:predicate <{p_iri}> ;
                  rdf:object ?o }} }} LIMIT 50""", graphs=graphs)
        if not res:
            return None
        best = next((x for x in res if x["s"].value in focus or x["o"].value in focus), res[0])
        o = best["o"]
        o_label = F.label_of(store, o.value) if isinstance(o, ox.NamedNode) else o.value
        return f"{F.label_of(store, best['s'].value)} --{V.local_name(p_iri)}--> {o_label}"

    chosen: dict[str, dict] = {}
    for p_iri, u in usage.items():  # map section order: nearest the start classes first
        if len(chosen) >= max_props:
            break
        chosen[p_iri] = {**props[p_iri], "used_as": u["lines"][:3], "example": example(p_iri), "uses": u["count"]}
    rest = [p for p in props.values() if p["iri"] not in chosen]
    if rest and len(chosen) < max_props:
        vecs = ctx.embedder.embed([f'{p["label"]} {p["description"]}' for p in rest])
        qv = ctx.embedder.embed_one(question)
        scores = vecs @ qv
        for n in np.argsort(-scores)[:min(k, max_props - len(chosen))]:
            if scores[n] > 0.15:
                chosen[rest[n]["iri"]] = rest[n]
    return list(chosen.values())


# ---- extraction + insert -------------------------------------------------------------
@dataclass
class ExtractionResult:
    run_id: str | None = None
    created_facts: list[str] = field(default_factory=list)
    reused_facts: list[str] = field(default_factory=list)
    entities: dict[str, str] = field(default_factory=dict)  # key -> iri
    new_entities: list[str] = field(default_factory=list)
    new_terms: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # human-readable reasons
    inserted: list[dict] = field(default_factory=list)  # triples for the retry prompt
    raw: dict = field(default_factory=dict)
    answerable: bool = True
    properties_offered: list[str] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)  # facts added to connect new facts to the question
    still_unlinked: list[str] = field(default_factory=list)  # entities still not reachable from the question
    reused_properties: list[str] = field(default_factory=list)  # "signatory -> signedBy"
    reused_classes: list[str] = field(default_factory=list)  # "Agreement -> Contract"
    upgraded_types: list[str] = field(default_factory=list)  # "Shipping Services Agreement: Entity -> Contract"
    reason: str = ""  # why the chunks do not answer the question


class Extractor:
    def __init__(self, ctx: AppContext, question: str, question_iri: str, chunks: list[dict],
                 matched_entities: list[dict] | None = None, matched_classes: list[dict] | None = None,
                 run_kind: str = "query"):
        self.ctx = ctx
        self.run_kind = run_kind  # "query" (a question) or "sync" (spreadsheet rows loaded at Sync)
        self.matched_entities = matched_entities or []
        self.matched_classes = matched_classes or []
        self.store = ctx.store
        self.question = question
        self.question_iri = question_iri
        self.chunks = chunks
        self.ids = {f"C{n + 1}": c for n, c in enumerate(chunks)}
        self.by_iri = {c["iri"]: c for c in chunks}
        self.auto = ctx.settings.auto_accept
        self.status = V.LIVE if self.auto else V.PENDING
        self.res = ExtractionResult()

    # -- run --------------------------------------------------------------------------
    def run(self, write_lock=None) -> ExtractionResult:
        """Extract facts from the chunks and store them.

        write_lock: when given, the extraction call runs without it and only resolving + storing takes it
        (background learning). Callers that already hold the store lock pass nothing."""
        ents = entities_in_chunks(self.ctx, list(self.by_iri))
        seen = {e["iri"] for e in ents}
        focus = ents + [e for e in self.matched_entities if e["iri"] not in seen]
        props = lookup_properties(self.ctx, self.question, focus, classes=self.matched_classes)
        self.res.properties_offered = [p["label"] for p in props]
        classes = live_classes(self.store)
        examples = class_examples(self.store, 3)
        payload_chunks = [{"id": cid, "file": self.store.value(c["file"], V.kg("path")).value
                           if self.store.value(c["file"], V.kg("path")) else c["file"], "text": c["text"]}
                          for cid, c in self.ids.items()]
        chunk_ents = [{"iri": e["iri"], "label": e["label"], "type": e["type"], "aliases": e["aliases"]} for e in ents]
        anchors = [{"iri": e["iri"], "label": e["label"]} for e in self.matched_entities]
        out = tasks.extract(
            self.ctx.llm, self.question, payload_chunks, chunk_ents, props,
            [{"iri": c["iri"], "label": c["label"], "description": c["description"],
              "examples": examples.get(c["iri"], []),
              **({"generic": True} if is_generic_class(c["iri"]) else {})} for c in classes],
            question_entities=anchors,
        )
        self.res.raw = out
        self._log_raw(out)
        if not out.get("answerable"):
            self.res.answerable = False
            self.res.reason = out.get("reason") or "the retrieved text does not state the answer"
            return self.res
        with write_lock if write_lock is not None else nullcontext():
            self._resolve_entities(out["entities"], {e["iri"] for e in F.live_entities(self.store)})
            self._resolve_properties(out["facts"], props)
            self._insert_facts(out["facts"])
            self._link_to_question(payload_chunks, chunk_ents, props, anchors)
        return self.res

    # -- connecting new facts to the question -----------------------------------------
    def _unlinked(self) -> list[str]:
        """Entities of facts stored in this run that no path of entity links (any length, either direction,
        live facts plus this run's) connects to an entity the question names."""
        anchors = {e["iri"] for e in self.matched_entities}
        if not anchors or not self.res.inserted:
            return []
        run = self.res.run_id
        adj: dict[str, set[str]] = {}
        for f in F.all_facts(self.store, (V.LIVE, V.PENDING)):
            if f.status == V.PENDING and V.run_id_of(f.graph) != run:
                continue
            if isinstance(f.o, ox.NamedNode) and F.is_entity(f.o.value):
                adj.setdefault(f.s, set()).add(f.o.value)
                adj.setdefault(f.o.value, set()).add(f.s)
        reached, todo = set(anchors), list(anchors)
        while todo:
            for n in adj.get(todo.pop(), ()):
                if n not in reached:
                    reached.add(n)
                    todo.append(n)
        loose = []
        for d in self.res.inserted:
            ends = [d["s"]] + ([d["o"]] if d.get("o") and F.is_entity(d["o"]) else [])
            if not any(e in reached for e in ends) and d["s"] not in loose:
                loose.append(d["s"])
        return loose

    def _link_to_question(self, payload_chunks, chunk_ents, props, anchors) -> None:
        """Real fix for "the answer is stored but can't be reached": if new facts don't connect to what the
        question names, ask once for the linking facts in the same chunks (same quote/value checks)."""
        loose = self._unlinked()
        if not loose:
            return
        unlinked = [{"iri": e, "label": F.label_of(self.store, e)} for e in loose]
        out = tasks.extract_links(self.ctx.llm, self.question, payload_chunks, anchors, unlinked,
                                  chunk_ents + [u for u in unlinked if u["iri"] not in {c["iri"] for c in chunk_ents}],
                                  props)
        before = len(self.res.inserted)
        if out["facts"]:
            self._resolve_entities(out["entities"], {e["iri"] for e in F.live_entities(self.store)})
            self._resolve_properties(out["facts"], props)
            self._insert_facts(out["facts"])
        new = self.res.inserted[before:]
        self.res.linked = [f"{d['s_label']} -{V.local_name(d['p'])}-> {d.get('o_label') or d.get('value')}" for d in new]
        still = self._unlinked()
        self.res.still_unlinked = [F.label_of(self.store, e) for e in still]

    def ensure_run(self) -> str:
        if self.res.run_id is None:
            self.res.run_id = F.new_run_id(self.run_kind)
            F.create_run(self.store, self.res.run_id, self.run_kind, "accepted" if self.auto else "pending",
                         question=self.question_iri, derived_from=list(self.by_iri))
        return self.res.run_id

    @property
    def g(self) -> str:
        return V.g_enrich(self.ensure_run())

    # -- entities ----------------------------------------------------------------------
    def _grounded(self, label: str, aliases: list[str]) -> list[str]:
        """Chunks (retrieved) whose text contains the label or an alias."""
        names = [n for n in [label, *aliases] if n and n.strip()]
        out = []
        for c in self.chunks:
            text = H.norm_ws(c["text"])
            if any(H.norm_ws(n) in text for n in names) or any(_row_grounded(n, c["text"]) for n in names):
                out.append(c["iri"])
        return out

    def _resolve_entities(self, raw_entities: list[dict], live_iris: set[str]) -> None:
        pending_new = []
        upgrades: list[tuple[str, dict, str]] = []  # (existing entity, proposed class, label)
        for e in raw_entities:
            if not isinstance(e, dict):
                continue
            key, label = str(e.get("key") or e.get("label") or ""), str(e.get("label") or "").strip()
            if not key or not label:
                continue
            aliases = [str(a) for a in e.get("aliases") or [] if a]
            cls = e.get("class") if isinstance(e.get("class"), dict) else {}
            existing = e.get("existing")
            if existing and existing in live_iris:
                self.res.entities[key] = existing
                self._mentions(existing, self._grounded(label, aliases) or self._grounded(F.label_of(self.store, existing), []))
                if cls:
                    upgrades.append((existing, cls, label))
                continue
            chunks = self._grounded(label, aliases)
            if not chunks:
                self.res.dropped.append(f"entity '{label}' is not in the retrieved chunks (not created)")
                continue
            pending_new.append((key, label, aliases, cls, chunks))
        # one LLM check of the new entities against all live entity labels
        matches = tasks.resolve(self.ctx.llm, [{"name": p[1], "type": (p[3] or {}).get("label")} for p in pending_new],
                                [{"iri": x["iri"], "label": x["label"], "aliases": x["aliases"], "type": x["type"]}
                                 for x in F.live_entities(self.store)]) if pending_new else {}
        to_create = []
        for key, label, aliases, cls, chunks in pending_new:
            target = matches.get(label)
            if target:
                self.res.entities[key] = target
                if label.lower() != F.label_of(self.store, target).lower():
                    self.store.add(target, V.SKOS_ALT, lit(label), self.g)
                self._mentions(target, chunks)
                if cls:
                    upgrades.append((target, cls, label))
                continue
            to_create.append((key, label, aliases, cls, chunks))
        upgrades = [u for u in upgrades if self._only_generic_types(u[0])]
        # one LLM check of the proposed new classes against all live classes (like properties)
        self._resolve_classes([(cls, label) for _, label, _, cls, _ in to_create] + [(cls, label) for _, cls, label in upgrades])
        for key, label, aliases, cls, chunks in to_create:
            target = F.new_entity_iri(self.store, label)
            class_iri = self._class_for(cls)
            self.store.add_many([
                (target, V.RDF_TYPE, iri(class_iri), self.g),
                (target, V.RDFS_LABEL, lit(label), self.g),
            ] + [(target, V.SKOS_ALT, lit(a), self.g) for a in aliases if a.lower() != label.lower()])
            if self.status != V.LIVE:
                self.store.set_status(target, self.status)
            self.res.entities[key] = target
            self.res.new_entities.append(target)
            self._mentions(target, chunks)
        for target, cls, label in upgrades:
            self._upgrade_type(target, cls)

    def _entity_types(self, entity: str) -> set[str]:
        return {q.object.value for q in self.store.quads(s=entity, p=V.RDF_TYPE)}

    def _only_generic_types(self, entity: str) -> bool:
        return all(is_generic_class(t) for t in self._entity_types(entity))

    def _upgrade_type(self, entity: str, cls: dict) -> None:
        """An existing entity typed only with a generic fallback (Entity/Concept) gets the specific class the
        extraction gives it. Append-only: the old type stays, the new rdf:type goes into this enrichment graph."""
        types = self._entity_types(entity)
        if not all(is_generic_class(t) for t in types):
            return
        class_iri = self._class_for(cls)
        if is_generic_class(class_iri) or class_iri in types:
            return
        self.store.add(entity, V.RDF_TYPE, iri(class_iri), self.g)
        old = ", ".join(sorted(V.local_name(t) for t in types)) or "untyped"
        self.res.upgraded_types.append(f"{F.label_of(self.store, entity)}: {old} -> {V.local_name(class_iri)}")

    def _mentions(self, entity: str, chunks: list[str]) -> None:
        for c in chunks:
            if not self.store.quads(s=c, p=V.kg("mentions"), o=iri(entity)):
                self.store.add(c, V.kg("mentions"), iri(entity), self.g)

    # -- ontology terms ----------------------------------------------------------------
    def _define(self, term: str, rdf_type: str, label: str, comment: str, parent: str | None = None) -> None:
        quads = [(term, V.RDF_TYPE, iri(rdf_type), None), (term, V.RDFS_LABEL, lit(label), None),
                 (term, V.RDFS_COMMENT, lit(comment or label), None)]
        if parent:
            quads.append((term, V.RDFS_SUBCLASS, iri(parent), None))
        graphs = [self.g] + ([V.G_ONTOLOGY] if self.auto else [])
        for g in graphs:
            self.store.add_many([(s, p, o, g) for s, p, o, _ in quads])
        self.store.add(term, V.kg("termStatus"), lit("accepted" if self.auto else "proposed"),
                       V.G_ONTOLOGY if self.auto else self.g)
        self.store.add(term, V.kg("proposedBy"), iri(self.g), V.G_META)
        if self.status != V.LIVE:
            self.store.set_status(term, self.status)
        self.res.new_terms.append(term)

    def _term_exists(self, term: str) -> bool:
        return bool(self.store.quads(s=term, p=V.RDF_TYPE)) and self.store.status(term) in (V.LIVE, V.UNUSED, V.PENDING)

    @staticmethod
    def _class_iri(given) -> str | None:
        if not isinstance(given, str) or not given:
            return None
        return V.KG + given[3:] if given.startswith("kg:") else given

    def _needs_new_class(self, cls: dict, valid: dict, by_label: dict) -> str | None:
        """The label of a class this proposal would create (None if it names an existing class)."""
        if not isinstance(cls, dict) or self._class_iri(cls.get("iri")) in valid:
            return None
        label = str(cls.get("label") or "").strip()
        if not label or label.lower() in by_label or self._term_exists(V.term_iri(V.pascal(label))):
            return None
        return label

    def _resolve_classes(self, proposals: list[tuple[dict, str]]) -> None:
        """Before any new class is created: one LLM check of the proposed labels against every live class,
        so an 'Agreement' is stored as the existing Contract (like property resolution)."""
        self.class_alias: dict[str, str] = getattr(self, "class_alias", {})
        classes = live_classes(self.store)
        valid = {c["iri"]: c for c in classes}
        by_label = {c["label"].lower(): c["iri"] for c in classes}
        new: dict[str, dict] = {}
        for cls, example in proposals:
            label = self._needs_new_class(cls, valid, by_label)
            if label and label not in self.class_alias:
                new.setdefault(label, {"label": label, "description": str(cls.get("description") or ""),
                                       "example": example})
        if not new:
            return
        examples = class_examples(self.store, 3)
        existing = [{"iri": c["iri"], "label": c["label"], "description": c["description"],
                     "examples": examples.get(c["iri"], [])}
                    for c in classes if not is_generic_class(c["iri"])]
        try:
            matches = tasks.resolve_classes(self.ctx.llm, list(new.values()), existing)
        except Exception:  # a failed check never blocks extraction: the classes are created as proposed
            matches = {}
        for label, target in (matches or {}).items():
            if target in valid and not is_generic_class(target):
                self.class_alias[label] = target
                self.res.reused_classes.append(f"{label} -> {valid[target]['label']}")

    def _class_for(self, cls: dict) -> str:
        """Class for an entity: an existing specific class, a resolved alias, a new class; the generic
        fallback (Entity/Concept) only as the last resort."""
        cls = cls if isinstance(cls, dict) else {}
        valid = {c["iri"]: c for c in live_classes(self.store)}
        by_label = {c["label"].lower(): c["iri"] for c in valid.values()}
        given = self._class_iri(cls.get("iri"))
        label = str(cls.get("label") or "").strip()
        if given in valid and not is_generic_class(given):
            return given
        if label.lower() in by_label and not is_generic_class(by_label[label.lower()]):
            return by_label[label.lower()]
        alias = getattr(self, "class_alias", {}).get(label)
        if alias:
            return alias
        if label and label.lower() not in by_label:
            term = V.term_iri(V.pascal(label))
            if self._term_exists(term):
                return term
            parent = self._class_iri(cls.get("parent"))
            parent_iri = parent if parent in valid else by_label.get(str(cls.get("parent") or "").lower(), V.kg("Entity"))
            self._define(term, V.OWL_CLASS, label, str(cls.get("description") or ""), parent_iri)
            return term
        # last resort: the generic class the extraction named, else Concept
        if given in valid:
            return given
        return by_label.get(label.lower(), V.kg("Concept"))

    def _resolve_properties(self, raw_facts: list[dict], offered: list[dict]) -> None:
        """Before any new property is created: one LLM check of the proposed names against every live
        property, so `signatory` is stored as the existing `signedBy` (like entity resolution)."""
        self.prop_alias: dict[str, str] = {}
        new: dict[str, dict] = {}
        for fct in raw_facts:
            prop = fct.get("property") if isinstance(fct.get("property"), dict) else {"name": str(fct.get("property"))}
            given = prop.get("iri")
            if given and self._term_exists(given if not given.startswith("kg:") else V.KG + given[3:]):
                continue
            name = str(prop.get("name") or prop.get("label") or "").strip()
            if not name or self._term_exists(V.term_iri(V.camel(name))):
                continue
            subj = F.label_of(self.store, self.res.entities[str(fct.get("subject"))]) \
                if str(fct.get("subject")) in self.res.entities else str(fct.get("subject"))
            obj = fct.get("object") or {}
            o_label = obj.get("value") if isinstance(obj, dict) and "value" in obj else \
                (F.label_of(self.store, obj["iri"]) if isinstance(obj, dict) and obj.get("iri") else
                 (obj.get("entity") if isinstance(obj, dict) else obj))
            new.setdefault(name, {"name": name, "description": str(prop.get("description") or ""),
                                  "example": f"{subj} --{name}--> {o_label}"})
        if not new:
            return
        used = {p["iri"]: p for p in offered}
        existing = [{"iri": p["iri"], "label": p["label"], "description": p["description"],
                     **({"used_as": used[p["iri"]]["used_as"], "example": used[p["iri"]]["example"]}
                        if p["iri"] in used and "used_as" in used[p["iri"]] else {})}
                    for p in live_properties(self.store)]
        for name, target in tasks.resolve_properties(self.ctx.llm, list(new.values()), existing).items():
            if target:
                self.prop_alias[name] = target
                self.res.reused_properties.append(f"{name} -> {V.local_name(target)}")

    def _log_raw(self, out: dict) -> None:
        """Keep the model's raw extraction for tuning (DATA_DIR/logs/extract-<time>.json). Best effort."""
        try:
            import json
            import time
            d = self.ctx.settings.data_dir / "logs"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"extract-{time.strftime('%Y%m%d-%H%M%S')}-{abs(hash(self.question)) % 10_000:04d}.json").write_text(
                json.dumps({"question": self.question, "output": out}, ensure_ascii=False, indent=1))
        except Exception:  # noqa: BLE001 - logging must never break a query
            pass

    def _specific_instead_of_vague(self, prop: str, subj: str, obj) -> str:
        """A vague property (relatedTo, associatedWith, ...) is replaced by the ONE specific property the
        schema map already uses between the same classes, e.g. BudgetLine -relatedTo-> Project becomes
        BudgetLine -forProject-> Project. Left as is when there is none or more than one candidate."""
        if V.local_name(prop).lower() not in VAGUE_PROPERTIES or not isinstance(obj, ox.NamedNode):
            return prop  # only entity links: a value's meaning can't be read off the classes
        s_classes = set(schema_map.classes_of(self.store, subj, self.runs_for_map))
        o_classes = set(schema_map.classes_of(self.store, obj.value, self.runs_for_map))
        candidates = {r.p for r in schema_map.get_map(self.store, self.runs_for_map)
                      if r.s_class in s_classes and r.o_class in o_classes
                      and V.local_name(r.p).lower() not in VAGUE_PROPERTIES}
        if len(candidates) != 1:
            return prop
        target = candidates.pop()
        self.res.reused_properties.append(f"{V.local_name(prop)} -> {V.local_name(target)}")
        return target

    @property
    def runs_for_map(self) -> tuple[str, ...]:
        return (self.res.run_id,) if self.res.run_id and not self.auto else ()

    def _property_for(self, prop: dict, object_is_entity: bool) -> str:
        if not isinstance(prop, dict):
            prop = {"name": str(prop)}
        alias = getattr(self, "prop_alias", {}).get(str(prop.get("name") or prop.get("label") or "").strip())
        if alias:
            return alias
        given = prop.get("iri")
        if given and given.startswith("kg:"):
            given = V.KG + given[3:]
        if given and self._term_exists(given):
            return given
        name = str(prop.get("name") or prop.get("label") or (V.local_name(given) if given else "relatedTo"))
        term = V.term_iri(V.camel(name))
        if self._term_exists(term):
            if self.store.status(term) == V.UNUSED and self.auto:
                self.store.set_status(term, V.LIVE)
            return term
        kind = prop.get("kind") or ("object" if object_is_entity else "datatype")
        rdf_type = V.OWL_OBJECT_PROPERTY if kind == "object" else V.OWL_DATATYPE_PROPERTY
        self._define(term, rdf_type, V.camel(name), str(prop.get("description") or ""))
        return term

    # -- facts ---------------------------------------------------------------------------
    def _object(self, obj) -> ox.NamedNode | ox.Literal | None:
        if isinstance(obj, dict):
            if obj.get("entity") is not None:
                target = self.res.entities.get(str(obj["entity"]))
                return iri(target) if target else None
            if obj.get("iri"):
                return iri(obj["iri"]) if F.is_entity(obj["iri"]) and self.store.is_live(obj["iri"]) else None
            if "value" in obj and obj["value"] is not None:
                return F.make_literal(obj["value"], obj.get("datatype"))
            return None
        if obj is None:
            return None
        if isinstance(obj, str) and obj in self.res.entities:
            return iri(self.res.entities[obj])
        return F.make_literal(obj, "xsd:decimal" if isinstance(obj, (int, float)) else None)

    def _insert_facts(self, raw_facts: list[dict]) -> None:
        for fct in raw_facts:
            subj = self.res.entities.get(str(fct.get("subject")))
            if not subj:
                self.res.dropped.append(f"fact on '{fct.get('subject')}' dropped: subject is not a grounded entity")
                continue
            obj = self._object(fct.get("object"))
            if obj is None:
                self.res.dropped.append(f"fact on '{fct.get('subject')}' dropped: object is not grounded")
                continue
            receipts = []
            for r in fct.get("receipts") or []:
                chunk = self.ids.get(str(r.get("chunk"))) or self.by_iri.get(str(r.get("chunk")))
                quote = str(r.get("quote") or "")
                if chunk is None:
                    self.res.dropped.append(f"receipt from unknown chunk {r.get('chunk')} dropped")
                    continue
                if not quote_check(quote, chunk["text"]):
                    self.res.dropped.append(f"quote not found in {chunk['iri']}: \"{quote[:80]}\"")
                    continue
                if not value_check(obj, quote):
                    self.res.dropped.append(f"value {obj.value} is not stated in the quote \"{quote[:80]}\"")
                    continue
                if chunk["iri"] not in {x[0] for x in receipts}:
                    receipts.append((chunk["iri"], quote))
            if not receipts:
                self.res.dropped.append(f"fact on '{F.label_of(self.store, subj)}' dropped: no receipt passed the quote check")
                continue
            prop = self._property_for(fct.get("property") or {}, isinstance(obj, ox.NamedNode))
            prop = self._specific_instead_of_vague(prop, subj, obj)
            self._add(subj, prop, obj, receipts)

    def _add(self, s: str, p: str, o, receipts: list[tuple[str, str]]) -> None:
        run = self.ensure_run()
        existing = [f for f in F.find_facts(self.store, s, p, o, statuses_ok=(V.LIVE, V.PENDING))
                    if f.status == V.LIVE or V.run_id_of(f.graph) == run]
        if existing:
            fact = existing[0]
            have = {r.chunk for r in F.receipts_of(self.store, fact.iri, (V.LIVE, V.PENDING))}
            for chunk, quote in receipts:
                if chunk not in have:
                    F.add_receipt(self.store, run, fact.iri, chunk, quote, self.status)
            self.res.reused_facts.append(fact.iri)
        else:
            fact = F.add_fact(self.store, run, s, p, o, self.status)
            for chunk, quote in receipts:
                F.add_receipt(self.store, run, fact.iri, chunk, quote, self.status)
            self.res.created_facts.append(fact.iri)
            for other in F.find_facts(self.store, s, p, None, statuses_ok=(V.LIVE,)):
                if other.iri != fact.iri and not F.same_value(other.o, o):
                    F.link_conflict(self.store, run, fact.iri, other.iri)
        d = {"s": s, "s_label": F.label_of(self.store, s), "p": p, "fact": True, "statement": fact.iri}
        if isinstance(o, ox.NamedNode):
            d.update(o=o.value, o_label=F.label_of(self.store, o.value))
        else:
            d.update(value=o.value, datatype=o.datatype.value if o.datatype is not None else None)
        self.res.inserted.append(d)


_LABEL_PARTS = re.compile(r"\s+[–—-]\s+|\s*\|\s*|\s*/\s*")


def _row_grounded(label: str, chunk_text: str) -> bool:
    """A composite table-row label ('Project Phoenix – Kubernetes training') is grounded when every
    part appears in ONE line of the chunk (one table row)."""
    parts = [H.norm_ws(p) for p in _LABEL_PARTS.split(label) if p.strip()]
    if len(parts) < 2:
        return False
    return any(all(p in H.norm_ws(line) for p in parts) for line in chunk_text.splitlines())


def _norm_quote(text: str) -> str:
    # table rows are rendered "a | b | c": tolerate different spacing around the cell separators
    return re.sub(r"\s*\|\s*", " | ", H.norm_ws(text))


def quote_check(quote: str, chunk_text: str) -> bool:
    """A quote passes only if it appears in the chunk text (whitespace/case-insensitive)."""
    return bool(quote.strip()) and _norm_quote(quote) in _norm_quote(chunk_text)


_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
_NUMERIC_TYPES = {"decimal", "integer", "int", "float", "double", "long", "short", "nonNegativeInteger",
                  "positiveInteger"}


def _numbers_in(text: str) -> set[float]:
    """Numbers written in a quote: 50,000 / 50.000 / 50 000 / 1.5 / 1,5 / small number words."""
    out: set[float] = set()
    for m in re.finditer(r"\d+(?:[.,\u00a0\u202f ]\d+)*", text):
        raw = m.group(0)
        groups = re.split(r"[.,\u00a0\u202f ]", raw)
        out.add(float("".join(groups)))  # every separator a thousands separator
        if len(groups) == 2:  # or the last one a decimal point
            out.add(float(groups[0] + "." + groups[1]))
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in _NUMBER_WORDS:
            out.add(float(_NUMBER_WORDS[w]))
    return out


def value_check(obj, quote: str) -> bool:
    """A numeric literal must be written in its quote (no counting, summing or converting)."""
    if not isinstance(obj, ox.Literal) or obj.datatype is None:
        return True
    if obj.datatype.value.rsplit("#", 1)[-1] not in _NUMERIC_TYPES:
        return True
    try:
        value = float(obj.value)
    except ValueError:
        return False
    nums = _numbers_in(quote)
    # allow "50k" / "1.2 million" style scaling
    scaled = {n * k for n in nums for k in (1, 1_000, 1_000_000, 1_000_000_000)}
    return any(abs(value - n) < 1e-9 * max(1.0, abs(value)) for n in scaled)
