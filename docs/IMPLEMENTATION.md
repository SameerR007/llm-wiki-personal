# Knowledge Graph v1 — implementation guide

Read `docs/spec-v1.md` (the frozen v1 design) first. This file is the shared contract
between the backend and frontend builds. Where the two disagree, this file wins.

## Spec corrections (newer than spec-v1.md)

1. Entity resolution, at ingest AND at query time, is ONE small LLM check of the
   mention against all live entity labels. No normalized-name or embedding matching.
   A match reuses the node and keeps the new spelling as an alias (skos:altLabel).
2. A changed file's source graph is rebuilt, then its facts are re-checked per the
   "Changed file" rules (per-receipt staleness). Enrichments are not blanket-flagged.
3. The query's SPARQL is written from what the graph holds about the matched entities
   (describe step), never from a full ontology dump.
4. Auto-accept ON: no "unreviewed" badge; new items are highlighted as new, and the
   facts an answer used are highlighted too. Auto-accept OFF: new items go to a review
   queue and are excluded from other answers until accepted.
5. File node keeps summary + metadata; full text lives only on Chunk nodes.

## Scope

Build everything in spec v1 EXCEPT sections marked phase 2:
- NOT in v1: Checker LLM, backfill, class refinement, connectors other than the local folder.

## Repo layout

```
backend/            Python 3.12, FastAPI, uv-managed venv at backend/.venv
  app/{config,graph,llm,embeddings,vectorstore,parsers,ingest,agent,api}/
  tests/
frontend/           React + Vite + TypeScript, deps in frontend/node_modules
knowledge_base/     sample files for local testing (KB_DIR points here by default)
data/               graph store, vectors, backups (git-ignored)
docs/               spec, this guide, progress logs
```

Never install anything globally. Python: `uv venv --python 3.12 backend/.venv`.
Node: `npm install` inside `frontend/` only.

## Configuration (backend/.env, template in backend/.env.example)

```
KB_DIR=../knowledge_base
DATA_DIR=../data
LLM_PROVIDER=openai            # openai | offline
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=
LLM_MODEL=                     # user fills in
LLM_REASONING_EFFORT=high      # sent only if set
LLM_REASONING_EFFORT_LIGHT=low # query_terms, match, resolve, resolve_properties, resolve_classes; empty = same as above
EMBEDDING_PROVIDER=openai      # openai | offline
EMBEDDING_BASE_URL=https://api.openai.com/v1
EMBEDDING_API_KEY=
EMBEDDING_MODEL=text-embedding-3-small
VECTOR_BACKEND=local
SIMILARITY_THRESHOLD=0.55
SAME_FILE_LINKS=false
SAME_FILE_THRESHOLD=0.75
RELEVANCE_FLOOR=0.35
SEED_CHUNKS=3
CHUNKS_PER_FILE=5
AUTO_ACCEPT=true
```

Offline mode (no key): deterministic heuristics so ingest, sync, graph and UI work end to
end (summary = first sentences; mentions = capitalised multi-word names; hashed
embeddings). Tests use a scripted fake LLM for the query/extraction path.

## Vocabulary

- Ontology namespace `kg:` = `http://kg.local/ontology#`
- Resources `res:` = `http://kg.local/resource/` → `res:folder/…`, `res:file/…`,
  `res:chunk/…`, `res:ent/…`, `res:question/…`, `res:stmt/…`, `res:run/…`
- Named graphs `http://kg.local/graph/…`: `ontology`, `source/<file-id>`,
  `ingest/<file-id>`, `similarity`, `enrich/<run-id>`, `questions`, `meta`
- Status values (on statement/fact nodes, entities, terms, files):
  `live | stale | superseded | removed | orphaned | unused | rejected | pending`
- Chat queries read ONLY live data graphs (never questions, meta, or non-live items).
  The backend adds the FROM clauses; the LLM never chooses graphs.

## REST API (FastAPI, http://localhost:8000, all under /api, JSON)

| Method | Path | Body / query | Response |
| --- | --- | --- | --- |
| GET | /api/health | | `{ok, offline, model, …, kb_dir, file_count, last_sync_at}` (see clarifications 10, 19) |
| GET | /api/suggestions | `refresh?` | `{questions:[..], source, generated_at, fingerprint, file_count, kb_dir}` (clarification 19) |
| GET | /api/settings | | settings object (keys from .env tunables + `auto_accept`) |
| PATCH | /api/settings | partial settings | settings object |
| POST | /api/sync/preview | | `{new:[{path, suggested_predecessors:[path]}], changed:[path], deleted:[path], unchanged:int, estimated_llm_calls:int}` |
| POST | /api/sync/run | `{new_versions:{new_path: old_path}}` | `{job_id}` |
| GET | /api/jobs/{id} | | `{id, status: running\|done\|failed, progress:0..1, message, result}` |
| POST | /api/query | `{question}` | **SSE stream** (see below) |
| GET | /api/graph | `include_stale`, `include_questions`, `layers` (csv of structure,mentions,similarity,enrichment) | `{nodes:[Node], edges:[Edge]}` |
| GET | /api/node | `iri` | `NodeDetail` |
| GET | /api/edge/evidence | `s`, `p`, `o` | `{receipts:[Receipt]}` |
| GET | /api/enrichments | | `[{graph_id, kind: query\|sync, question, created_at, review_status, triple_count}]` |
| GET | /api/enrichments/{graph_id} | | `{graph_id, nodes:[Node], edges:[Edge]}` (its diff) |
| POST | /api/enrichments/{graph_id}/accept | | `{ok}` |
| POST | /api/enrichments/{graph_id}/reject | | `{ok}` |
| GET | /api/review-queue | | same shape as /api/enrichments, pending only |
| GET | /api/files | | `[{path, iri, status, chunks, hash}]` |
| POST | /api/files/new-version | `{new_path, old_path}` | `{ok}` |
| POST | /api/sparql | `{query}` | `{vars:[..], rows:[{..}]}` or `{boolean}` (read-only; raw console, sees everything) |
| GET | /api/schema-map | | `{rows:[{subject_class, property, object_class, count, line}]}` (class-level map of live facts; `object_class` is a class IRI, `"Thing"` or `"value"`) |
| POST | /api/purge/preview | `{before?: ISO date}` | `{counts:{stale, superseded, removed, orphaned, unused, rejected}}` |
| POST | /api/purge | `{before?, backup: bool}` | `{backup_path?, deleted:{…}}` |

Types:

```
Node   = {id: iri, label, kind: folder|file|chunk|entity|class|question, type?: class label,
          layer: structure|mentions|similarity|enrichment|questions, status, graph}
Edge   = {id, source, target, predicate, label, layer, status, graph, score?}
Receipt= {statement, quote, chunk, file, status}
NodeDetail = {iri, label, kind, types:[..], status, aliases:[..],
              properties:[{predicate, label, value, is_iri, graph, status}],
              incoming:[Edge], outgoing:[Edge],
              mentioned_in:[{chunk, file}], receipts:[Receipt], text?: chunk text}
```

### Query SSE events (`Content-Type: text/event-stream`, each `data:` is JSON)

```
{type:"step", stage:"record|try_graph|match|describe|retrieve|extract|resolve|insert|sparql|answer", message}
{type:"sparql", query}
{type:"triples", graph_id, nodes:[Node], edges:[Edge]}      // what this question added
{type:"answer", status:"answered|no_data|failed", text, rows, sources:[Receipt],
                used_facts:[Edge], created_graph?: graph_id}
{type:"done"}
```

The frontend highlights `triples` nodes/edges as new and `used_facts` as used.

## Dev servers

- Backend: `cd backend && .venv/bin/uvicorn app.main:app --port 8000`
- Frontend: `cd frontend && npm run dev` (port 5173, proxies /api → 8000)

## Progress logs

Each build writes its own log and updates it as features land:
- `docs/progress-backend.md`, `docs/progress-frontend.md`
Format: a checklist of the tracker features it owns (Done / In progress / Not started),
plus "Deviations" and "Needs the user" sections.

## Clarifications (backend ↔ frontend, agreed after the first build)

1. `GET /api/jobs/{id}` for a finished sync: `result` includes `graph_ids: [...]` (the sync
   enrichment graph ids it created; empty if the sync changed no facts), plus counts
   (`new`, `changed`, `deleted`, `facts_added`, `conflicts`, `superseded`, ...) and
   `highlight: {nodes:[iri], edges:[edge id]}`.
2. Graph ids in the API are short names, e.g. `enrich/q-1a2b3c4d5e` (query) or
   `enrich/sync-1a2b3c4d5e` (sync). Routes use `{graph_id:path}`, so both
   `/api/enrichments/enrich/q-…/accept` and `/api/enrichments/enrich%2Fq-…/accept` work
   (a bare run id is accepted too). `Node.graph` / `Edge.graph` use the same short form
   (`source/<file-id>`, `ingest/<file-id>`, `similarity`, `enrich/<run-id>`, ...).
3. Settings keys are lowercase: `auto_accept, similarity_threshold, same_file_links,
   same_file_threshold, relevance_floor, seed_chunks, chunks_per_file`; PATCH takes the same
   names (other keys are ignored). GET also returns read-only info (provider, model, base URL,
   `offline`, `problems`); API keys are never returned.
4. Edge ids are stable everywhere (`/api/graph`, SSE `triples`, `used_facts`,
   `/api/enrichments/{id}`): `id = sha1(source + "|" + predicate + "|" + target)[:16]`.
   Fact edges also carry `fact: true` and `statement` (the rdf:Statement IRI).
   A literal-valued fact points at a value node `lit:<hash>` with `kind: "entity"`,
   `type: "Literal"`, `label` = the value; `/api/node?iri=lit:…` returns the fact and receipts.
5. `/api/graph` always returns both endpoint nodes of every returned edge, even if they belong
   to another layer (e.g. chunk nodes for similarity edges).
6. `before` in `/api/purge/preview` and `/api/purge` is an ISO 8601 timestamp (a date also works).
7. With `include_stale=false`, items with status `pending` are still returned.
8. `rdf:type` (entity → class) and `rdfs:subClassOf` edges and class nodes (`kind: "class"`)
   are in the `classes` layer; `layers` accepts `classes`. Default (no `layers`) = all five.
9. The query stream may send `{type:"error", message}` before its final `answer` (status
   `failed`) and `done`, e.g. when the online provider is selected but not configured.
10. `GET /api/health` → `{ok, offline, model, configured, problems:[..], llm_provider,
    embedding_provider}`; `ok` is false when the selected provider is not configured.
11. Strict "not found" (2026-11-15). Every case where the files do not answer ends in ONE answer:
    `{type:"answer", status:"no_data", text:"Your files don't contain this information.", reason}`.
    Gates: nothing above the relevance floor; extraction says `answerable:false` (nothing stored);
    no fact passes the quote and value checks; the answer step says `answers_question:false`
    (that question's enrichment is rejected); or the rows have no source quotes. A numeric fact
    value must be written in its quote (no counting, summing or converting).
12. List questions and term reuse (2026-11-15).
    - `query_terms` also returns `list_question`. A list question that the graph answers still
      searches the files (twice the seed chunks, up to 24 chunks), stores any new items, re-runs the
      graph's query and the new one, and answers from whichever finds more. If the files add nothing,
      it answers from the graph's rows.
    - Extraction is offered every property the graph already uses around the question: on facts that
      touch the matched entities or the entities in the chunks (both directions), and on members of the
      matched classes and of those entities' classes, each with `used_as` and an `example`.
    - Before any new property is created, `resolve_properties` checks the proposed names against all
      live properties (like entity resolution); a match reuses the existing property.
13. Route planning over the schema map (2026-11-16).
    - The schema map is a class-level summary of live facts: rows `Contract --forProject--> Project (n)`
      (`value` = literal; untyped = `Thing`; a generic class counts only when no specific one exists).
      It is cached and rebuilt after any store write. `GET /api/schema-map` returns it.
    - Graph-first SPARQL: the LLM gets the anchors (matched entities with their facts one level in
      both directions) and the map section reachable from their classes (both directions, any depth),
      plans a route (step message `Planned route: …`) and writes one SELECT. Class filters are discouraged;
      if a query with `?x a kg:Class` finds nothing, the backend re-runs it without the class filter.
    - If the planned query finds nothing, up to 2 exploration rounds show the LLM the real neighbours
      (grouped by property with counts) and let it write a new query or look further; then the file
      fallback runs as before. Exploration steps use stages `describe` and `sparql`.
    - Facts on a multi-hop route count as used (sources/used_facts) even when the intermediate entities
      are not selected.
    - Extraction's offered properties (Clarification 12) now come from the same map section.
13. Hybrid answering (2026-11-16; `QUERY_MODE=hybrid`, the default; `graph_first` keeps the v1 flow).
    - `query_terms` also returns `shape` (fact, list, comparison, negation, connection, why, how,
      summary, yesno) and `needs_links`. Graph leads fact/list/comparison/negation/connection/yesno;
      text leads why/how/summary.
    - The graph side and the text side run in parallel (`app/agent/hybrid.py`):
      graph = the matched entities' own facts (both directions) + a planned SPARQL route for
      graph-led shapes; links are followed further (exploration) only when `needs_links`; a
      connection question also searches the shortest real chain between the two entities (any
      length, safety cap 6). Text = embedding search, boosted for chunks that mention a matched entity.
    - `compose_answer` gets facts (F ids, with quotes and conflicts) and passages (C ids). Every
      sentence has a kind: claim (cites evidence), calculation (works out a value from stated inputs,
      shows the working, cites the inputs) or explanation (connecting text, no evidence, adds no fact).
      No content rules in code: a separate `check_answer` review sees each sentence with the FULL text
      of what it cites and keeps claims the source states, calculations with stated inputs and correct
      working, explanations that add nothing new; the answer is shown only if it answers the question
      asked. Computed values are shown in answers, never stored as graph facts.
    - Answer statuses: `answered | partial | no_data` (+ `failed` on errors). The answer event adds
      `missing`, `shape`, `timings` and `learn_job`.
    - Learning after answering: for graph-led shapes, a job (`GET /api/jobs/{learn_job}`) extracts
      relational facts from the cited passages; its result has `graph_id`, `nodes`, `edges`,
      `created`, `reused`, `changes`. Why/how/summary answers store nothing.
    - Conflicts: a fact vs the passage it came from: the passage wins. Facts from different files
      that disagree: both shown, no winner.
14. Sync loads spreadsheet/table rows (`sectionKind "sheet"`) into the graph (one extraction per file,
    enrich/sync-… run). The Sync result adds `table_rows` and `changes` (what changed in what the
    graph already knew: new information, conflicts, more evidence, no longer supported).
15. `backend/eval/`: `questions.json` (core 19 + kinds 18, expected answers) and `run_eval.py`
    (scores answers against a running backend; results in `eval/results/`, git-ignored).
16. Hybrid latency and review fixes (2026-11-17).
    - A question asked while a Sync (or another store write) holds the store lock first emits
      `{type:"step", stage:"record", message:"Waiting for a running sync or graph update to finish"}` and
      waits; `timings` may then include `wait`. Answers are never built from a half-synced graph/index.
    - Background learning runs the extraction model call WITHOUT the store lock; only resolving and
      storing take it, so the next question is not blocked behind a slow extraction.
    - LLM calls have per-step timeouts (one SDK retry): light steps (query_terms, match, resolve*) 15 s,
      answer steps (write_sparql, explore_route, compose_answer, check_answer, answer) 60 s, ingest and
      extraction keep the long timeout. A failed route-planning call no longer fails the question: the
      graph side falls back to the matched entities' own facts and the text side still answers.
    - `compose_answer` passages carry `file_summary`; the review sees `Passage from <path> (file summary:
      …)` so a section such as "## Leadership" is known to belong to its file's subject. The claim itself
      must still be stated in the passage. A cited fact is reviewed with its quote AND the full source passage
      of that quote (a table row alone lacks its column headers and sheet name). `partial` now means part of what was asked is stated; related
      information plus "X is not stated" is `no_data`; a yes/no question whose evidence states the scope
      (e.g. only for another country) is answered from that scope.
    - The backend console logs each LLM call (`llm <task> <secs>s (effort …)`) and SDK retries.
17. Optional tracing with a self-hosted Langfuse (2026-11-17).
    - Settings `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `APP_ENV`; tracing is on only when the
      first three are set and the `langfuse` package (Python SDK v5, OpenTelemetry-based) is importable. Off = no-op,
      the package is not imported. `GET /api/health` and `GET/PATCH /api/settings` add `tracing: true|false`
      (and settings `app_env`); keys are never returned.
    - All tracing goes through `app/tracing.py`. One generation per model call in `OpenAIProvider.complete`
      (name = task, model, reasoning effort, timeout, input messages, parsed output, duration, token usage incl.
      reasoning/cached tokens, attempt, SDK retries; level ERROR on failure, WARNING on an invalid-JSON retry) and one
      `embedding` observation per embeddings call (a batch is shown by size, not its text).
    - One trace `question` per question (hybrid and graph_first): spans `understand`, `graph_side`, `text_side`,
      `compose`, `review`; output = answer text + status; metadata = shape, needs_links, matches, outcome, timings,
      cited counts; tags = environment, `question`, query mode, `outcome:<status>`. The two search threads and the
      learning job run in a copy of the question's context (`contextvars`), so their spans and LLM calls are
      children of the question trace (`learn` span: created/reused facts, changes) even after the answer was sent.
    - One trace `sync` per Sync: spans `ingest` (per file), `remove`, `similarity`, `tables`, `recheck`; output =
      counts + change report.
    - Errors inside tracing are logged (rate-limited) and swallowed; spans are exported in the background and flushed
      on shutdown (FastAPI lifespan).
    - `observability/`: docker compose for self-hosted Langfuse v4 (official layout, images pinned, secrets in the
      git-ignored `observability/.env` generated by `langfuse.sh init`, headless `LANGFUSE_INIT_*` project/keys/user,
      UI on 127.0.0.1:3100). Langfuse v4 has no `GET /api/public/traces`; read traces with `GET /api/public/v2/observations`.
18. Chat-first UI and saved question views (2026-11-18).
    - Every `POST /api/query` gets a saved view (`app/history.py`, one JSON file per question under
      `DATA_DIR/questions/`). The API layer writes it from the stream events; **nothing under `app/agent` reads it**,
      so questions stay independent (no conversation memory). The `answer` event adds `question_id`.
    - The record: `{id, question, asked_at, status: running|answered|partial|no_data|failed|interrupted, steps:[{stage,
      message}], sparql:[..], triples?, answer: <answer event without type>, learn, cited_chunks:[{chunk, file, path}],
      error}`. `cited_chunks` = sources without a `statement` (text passages). `learn` is set from the learning job when it
      finishes (`JobManager.watch`): `{state: running|done|failed|interrupted, job_id, graph_id, nodes, edges, created,
      reused, changes, note, pending}`. After a backend restart, records still `running` become `interrupted`.
    - `GET /api/questions?limit=50&full=false` → recent questions, oldest first; summaries `{id, question, asked_at,
      status, used_facts, sources, cited_chunks, learn_state, new_facts, new_edges}`, or whole records with `full=true`.
      `GET /api/questions/{id}` → one record (404 if unknown). `DELETE /api/questions` → `{deleted}` (forgets the chat
      history only; the graph and learned facts are kept).
    - UI: the chat is the main screen; the graph pane (with the inspector) slides in only when the answer used graph
      facts or the question's learning job added nodes/edges, and draws only that question's highlights ("Used for this
      answer" in blue, "New facts from this question" in orange) unless "Show whole graph" is on. Clicking a source,
      "Show in graph" or the SPARQL panel of any question restores that question's one view, with the clicked source
      emphasised. The chat restores its history from `GET /api/questions?full=true` on load.
19. Knowledge folder info and suggested questions (2026-11-18).
    - `GET /api/health` also returns `kb_dir` (absolute, resolved `KB_DIR`), `file_count` (live indexed files) and
      `last_sync_at` (ISO time the last Sync job finished, from `DATA_DIR/sync_state.json`; older data dirs fall back to
      the newest sync enrichment run; `null` before the first Sync). No secrets.
    - `GET /api/suggestions` → `{questions, source: llm|offline|fallback|none, generated_at, fingerprint, file_count,
      kb_dir}`: about 4 short starter questions grounded in the indexed files, for the empty chat screen
      (`app/suggestions.py`; nothing under `app/agent` reads it).
      - Generated by ONE light LLM call (`tasks.suggest_questions`, in `OpenAIProvider.LIGHT_TASKS`) from the live files'
        titles (first section title or file name), summaries and keywords (up to 40 files) plus the 25 most mentioned
        live entities. The prompt asks for questions answerable from these files, in the files' language.
      - Cached in `DATA_DIR/suggestions.json` under a fingerprint of the live files (path + content hash). The Sync job
        regenerates them at its end when files were added, changed or removed (so: 1 extra call per Sync that changed
        files, 0 otherwise; the Sync preview estimate counts it); a request with a stale or missing cache regenerates
        lazily; `?refresh=true` forces it.
      - Offline provider: deterministic questions from file titles and entity names ("What does <title> say?",
        "What do my files say about <name>?"). If the LLM call fails, the same deterministic questions are cached with
        `source: "fallback"` until the file set changes.
      - No live files → `questions: []`, `source: "none"`, no call; the UI then says "Press Sync to index <kb_dir>".
    - UI: an older backend without these fields/endpoint still works: the folder comes from `GET /api/settings` →
      `kb_dir`, the file count from `GET /api/files`, and a 404 from `/api/suggestions` shows no starters.
20. Basis of a "why" (2026-11-18). A `no_data` answer from the hybrid flow may carry
    `why_evidence: {chunks:[{chunk, file, path}], facts:[Edge]}`: the passages and facts the answer step
    cited before the review rejected the answer, i.e. what the "Why" reason is based on. It is absent when
    nothing was cited (e.g. nothing above the relevance floor). The UI draws it as its own highlight
    (dotted violet, "Basis of the why") and offers "Show in graph" for such answers. The graph legend lists
    only the highlight kinds present in the current view (used, new, basis of the why, clicked source).
