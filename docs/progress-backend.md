# Backend progress

| # | Feature | Status |
| --- | --- | --- |
| 1 | Project setup (uv venv, requirements, .env.example) | Done |
| 2 | Graph store (pyoxigraph, named graphs, live filtering) | Done (tested) |
| 3 | LLM + embedding providers (OpenAI-compatible, offline) | Done |
| 4 | Vector store (local NumPy) | Done |
| 5 | Parsers | Done (tested) |
| 6 | Section-based chunking | Done (tested) |
| 7 | Sync scan + preview + background run | Done (tested) |
| 8 | Ingest LLM pass + entity resolution | Done (tested) |
| 9 | Chunk similarity links | Done (tested) |
| 10 | Sync re-checks (new/changed/deleted/new-version) | Done (tested) |
| 11 | Query: record, match, describe, SPARQL | Done (tested) |
| 12 | Embedding fallback | Done (tested) |
| 13 | Extraction with term lookup, quote check | Done (tested) |
| 14 | Answer from SPARQL, retry with inserted triples | Done (tested) |
| 15 | Questions graph | Done (tested) |
| 16 | Auto-accept / review queue | Done (tested) |
| 17 | Purge with preview + backup | Done (tested) |
| 18 | REST API + SSE + CORS | Done (tested; live smoke test passed) |

Tests: `cd backend && .venv/bin/python -m pytest -q` → 30 passed.
Contract clarifications agreed with the frontend are in docs/IMPLEMENTATION.md ("Clarifications").

## Deviations from spec

- **Hidden facts are retracted.** When a fact stops being live (stale/superseded), its asserted
  triple is removed from its enrichment graph and its rdf:Statement node moves to the meta graph
  (with `kg:originalGraph`). Nothing is lost (subject/predicate/object/receipts are kept), but
  chat SPARQL, which only sees live data graphs via backend-added FROM clauses, can never read it.
  Similarity links of changed/deleted files are retracted the same way (link node keeps the score).
- **Statuses live in the meta graph** (`kg:status`, `kg:statusChangedAt`); no status triple = live.
  Ontology terms additionally keep `kg:termStatus` core/proposed/accepted in the ontology graph.
- **Entity identity triples (type, label) are written into every mentioning file's ingest graph**,
  so an entity survives deletion of the file that first named it.
- **Changed files**: chunk IRIs are `res:chunk/<file-id>-<n>` and are reused when the source graph
  is rebuilt; old receipts keep their quote, and per-receipt staleness is decided by the re-check.
- **Re-checks never create entities**: if a re-checked object-property value names an unknown
  entity, the result is ignored (values only). Offline re-check only detects "same value" (string match).
- **Structured files** (code, spreadsheets) still use one LLM call for summary + keywords; their
  mentions come from structure (code: class symbols + capitalised names in comments; spreadsheets:
  values in name-like columns such as Vendor/Project/Owner).
- **Query-time conflicts**: if extraction finds a different value for an (entity, property) that
  already has a live fact, the two are linked with kg:conflictsWith (spec only describes this at sync).
- **Literal-valued facts** are drawn as value nodes `lit:<hash>` (kind "entity", type "Literal").
- **Offline embeddings** are hashed bag-of-words; their cosines are lower than real embeddings, so
  with the default SIMILARITY_THRESHOLD=0.75 and RELEVANCE_FLOOR=0.5 offline mode makes few links
  and often answers "no data". Offline extraction returns nothing (it never invents facts).
- **Sync preview estimate** = summary/mention calls + 1 resolution call per file + 1 re-check per
  entity with facts that the file names (string check); 0 when the offline provider is selected.
- pySHACL (listed in the spec stack) is not used: it belongs to the phase-2 checker.

## Needs the user

- `cp backend/.env.example backend/.env` and fill LLM_MODEL, LLM_BASE_URL, LLM_API_KEY,
  LLM_REASONING_EFFORT (and EMBEDDING_API_KEY, or it falls back to LLM_API_KEY). Until then
  /api/health reports `ok:false` with the missing keys, sync jobs fail with that message, and
  queries return an `error` event. For a keyless demo set `LLM_PROVIDER=offline` and
  `EMBEDDING_PROVIDER=offline` (consider `SIMILARITY_THRESHOLD=0.4`, `RELEVANCE_FLOOR=0.3`).
- Switching embedding providers changes vector dimensions: delete `data/` and sync again.
- Sample files: `backend/.venv/bin/python backend/scripts/make_sample_kb.py` regenerates
  `knowledge_base/` (the PDF says EUR 50,000/year for Phoenix hosting; the XLSX budget says 48,000).

## Class drift and table rows (2026-11-16)

- [x] Extraction is offered every live class with its description and up to 3 example member labels
  (`ontology.class_examples`); generic classes are flagged `generic: true`. The extract prompt says: same kind of
  thing -> existing class (an "agreement" is a Contract unless the graph has Agreement), subclass only for a real
  narrower kind, new class only when nothing fits, never the generic Entity/Concept for a named document /
  organisation / person / project when a specific class fits.
- [x] `tasks.resolve_classes(llm, new_classes[{label, description, example}], existing[{iri, label, description,
  examples}])` -> label -> iri|None: one check of all proposed new classes (choice new/subclass, or an unknown
  label) against all live non-generic classes before any class is created. A match reuses the class (no new term);
  `ExtractionResult.reused_classes` ("Agreement -> Contract") is shown in the query's resolve step. Missing,
  malformed or unknown answers (and the offline provider's `{}`) mean "no match".
- [x] Generic-type upgrade: when extraction refers to an existing entity (by `existing` iri or via entity
  resolution) whose only types are generic (`ontology.GENERIC_CLASSES`: kg:Entity, kg:Concept, owl:Thing) and gives
  it a specific class, that rdf:type is ADDED in the enrichment graph (old type kept).
  `ExtractionResult.upgraded_types` is shown in the resolve step. `_class_for` uses the generic class only as the
  last resort. Ingest's fallback type is kg:Concept (no change needed; such entities are upgraded the same way).
  `facts.live_entities` now reports the specific type over a generic one, reading types from any graph (types
  from enrichment runs only once the run is accepted, or when the run is in `include_pending_runs`).
- [x] Table rows as items: prompt guidance turns each row describing a thing into its own entity
  ("Project Phoenix – Kubernetes training") with one fact per column, quoted from the row line. Grounding accepts
  a composite label when all its parts (split on " – ", " - ", "|", "/") are on one line of the chunk; the quote
  check tolerates different spacing around "|"; the value check already works on row text.
- Tests: `tests/test_classes.py` (6 tests).

## Schema map and route planning (2026-11-16)

- Done: `app/graph/schema_map.py` - class-level map of live facts (one aggregating SPARQL; live/pending
  rules as chat queries; several types count under each, generic types only without a specific one,
  untyped = Thing), cached on the new `GraphStore.version` change counter (bumped by every write path,
  incl. `raw` access); `reachable_rows` / `reachable_section` (BFS over classes both directions, no hop
  limit; over the limit keeps nearest rows, then question-matching rows with the rows that lead to them).
- Done: `GET /api/schema-map`.
- Done: graph-first route planning (`tasks.write_sparql` now gets `schema_map` + `start_classes`, returns
  `route`); anchors = `describe(..., hops=1)`; class-filter relaxation (`drop_class_filters`) on zero rows;
  exploration fallback (`tasks.explore_route`, `describe.neighbourhood`, max 2 rounds) before the files.
- Done: `_used_facts` follows multi-hop routes (re-runs the query as `SELECT *`; skipped for aggregates).
- Done: `extraction.lookup_properties` uses the map section instead of scanning all facts.
- Tests: `tests/test_schema_map.py`, `tests/test_route.py`, schema-map endpoint test in `test_api.py`.
- Deviation: route facts are not found for aggregate queries (GROUP BY / COUNT): the older
  row-based matching still applies there.

