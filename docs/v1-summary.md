# Knowledge Graph v1: what was built, and the base for v2

Status as of 2026-11-18 (updated after the UI redesign). Version 1 is complete and works end to end with the real model
(`gpt-5.6-luna`, `text-embedding-3-large`). It is ready for a personal pilot on a real folder, not
yet for other people to rely on (see [Before production](#before-production)).

| Document | Role |
| --- | --- |
| [`spec-v1.md`](spec-v1.md) | The frozen v1 design you wrote and annotated. Not edited since the build started. |
| [`IMPLEMENTATION.md`](IMPLEMENTATION.md) | The build contract: API, events, settings, and dated clarifications 1–16. Wins over the spec where they differ. |
| [`progress-backend.md`](progress-backend.md), [`progress-frontend.md`](progress-frontend.md) | Per-feature build logs and storage-level deviations. |
| **This file** | How v1 relates to the spec, what changed and why, how well it works, and what v2 starts from. |

---

## 1. In one paragraph

A local web app turns a folder of files into an RDF knowledge graph. Each file becomes a node with
its folder path, summary, chunks and the named things it mentions; facts are added lazily when
questions need them, each with an exact quote as evidence. A question is answered from the graph
and the text **together**: the graph supplies facts and links across files, the text supplies
explanations and conditions. Every answer shows its sources, says "partly stated" or "not in your
files" when that is the truth, and the facts it used from the text are stored in the graph in the
background, so the graph grows where people actually ask. Everything the AI adds is highlighted and
can be accepted or rejected. Files stay in your folder; nothing is uploaded.

## 2. Spec sections and what happened to them

| Spec section | v1 status | Notes |
| --- | --- | --- |
| Guiding principles | **As specified** | Source is ground truth; append-only named graphs with provenance; manual purge only; swappable interfaces. |
| Architecture | **As specified** | One FastAPI backend, React UI, graph store + vector store + LLM. |
| Data model (layers, named graphs, statuses) | **As specified** | Small storage deviations, see [§5](#5-smaller-deviations-storage-level). |
| Ingest flow (Sync, preview, hash diff, chunking, mentions, similarity, re-checks) | **As specified, plus additions** | Entity matching is one LLM check (no name/embedding matching); spreadsheet rows are loaded at Sync; Sync reports what changed. |
| Query flow ("graph first, embeddings last") | **Replaced** by the hybrid flow | See [§3.1](#31-answering-hybrid-instead-of-graph-first). The v1 flow is still available as `QUERY_MODE=graph_first`. |
| Worked example | Covered | The sample folder reproduces it (Acme, Phoenix, the 50,000 vs 48,000 conflict). |
| Swappable interfaces | **As specified** | Source, Parser, LLMProvider, EmbeddingProvider, VectorStore, GraphStore; offline mode for keyless demos and tests. |
| Web UI (chat, graph, inspector, top bar, toggles) | **Reworked: chat first** | The spec's three panes became a chat-first screen; the graph slides in only when an answer used or added facts. See [§3.7](#37-chat-first-ui-and-saved-question-views-2026-11-18) and [§3.8](#38-redesigned-chat-screen-and-suggested-questions-2026-11-18). Plus "Partly stated", timings, learning status, Sync change report. |
| Backfill and class refinement | **Not built** (phase 2) | |
| Checker LLM | **Not built** (phase 2) | Its *ontology cleanup* role is partly covered by the resolution checks in [§3.4](#34-reuse-instead-of-duplicates). |
| Scaling path | **Not built** | Still the embedded start: Oxigraph + local NumPy vectors, in-process jobs. |
| Stack and repo layout | **As specified** | pySHACL is not used (it belongs to the phase-2 checker). |
| Limitations and guidelines | Still valid | Two limits got mitigations: conflicts are shown in answers and Sync reports; ontology synonyms are reduced by resolution checks. |
| Open decisions | **All resolved** | Model, base URL and effort in `.env`; full text on chunks; generic class seed; React + Vite; auto-accept on with highlighting and no badge. |

## 3. Major changes from the spec, and why

Each change came from testing with the real model. Dates are when they landed.

### 3.1 Answering: hybrid instead of graph-first

*Spec:* run SPARQL first; only if it fails, read text, extract facts, and answer **only** from SPARQL
over the enriched graph.
*Problem found:* answers took 50–100 s, explanations ("why", "summarize") were forced into the graph
where they don't belong, and "not stated exactly" questions were bluntly refused.
*v1 now (2026-11-16):*

1. **Understand** the question: names, kinds of things, its **shape** (fact, list, comparison,
   negation, connection, why, how, summary, yes/no) and whether it **needs links** across things.
   Match names and kinds against all entity and class labels (one LLM check, as in the spec).
2. **Search the graph and the text in parallel.**
   - Graph: the matched entities' own facts; for graph-led shapes a SPARQL query planned on the
     schema map; links are followed further **only when the question needs them**, to any depth
     (safety cap 6 links); "how is X connected to Y" searches the shortest real chain.
   - Text: embedding search, boosted for passages that mention the matched entities.
   - The shape decides which side leads: graph for fact/list/comparison/negation/connection/yes-no,
     text for why/how/summary. Both are always used.
3. **Compose one answer** from facts and passages. Sentences are of three kinds:
   *claims* (must cite a passage or fact), *calculations* (work out a value from stated inputs and
   show the working, e.g. `48,000 + 6,000 = 54,000`, citing every input) and *explanations*
   (connecting text, no source needed, may add no new fact).
4. **Independent review** (a separate model call) sees each sentence with the full text it cites,
   and removes claims the source doesn't state, calculations with assumed inputs or wrong working,
   and explanations that add facts. The answer is shown only if it answers the question asked.
   No hardcoded content checks in this step (your decision).
5. **Outcome:** `answered`, `partial` (part of what was asked is stated; the missing part is named)
   or `no_data` ("Your files don't contain this information", with the reason).
6. **Learn in the background:** for graph-led questions, a job extracts relational facts from the
   cited passages into the graph after the answer is shown. Explanations are never stored as facts;
   computed values are never stored either.

### 3.2 Strict "not in your files"

*Spec:* relevance floor + grounded entities.
*v1 adds (2026-11-15/16):* extraction must say whether the text actually states the answer before
anything is stored; stored facts must quote their chunk and numbers must match the quote; the answer
review rejects true-but-off-topic answers; "related facts + X is not stated" is `no_data`, not
`partial`. Questions with a false premise ("Why did Acme cancel…") are `no_data`.

### 3.3 Lists, conflicts and change reports

- **List questions** ("which / all / list") never stop at what the graph already knows; the text is
  searched too and new items are stored (2026-11-15).
- **Conflict rule** (your correction, 2026-11-16): a fact versus the passage it came from: the
  passage wins. Facts from **different** files that disagree are both shown with sources, no winner.
  The graph's cross-file links are evidence in their own right, not just copies of chunks.
- **What changed:** Sync and background learning report new information about existing entities,
  conflicts, extra evidence for known facts, and facts no longer supported.

### 3.4 Reuse instead of duplicates

*Spec:* entity resolution by normalized name, then embeddings, then an LLM check.
*v1:* one LLM check of every new entity against **all** live entity labels (spec correction 1), and
the same kind of check for new **property** and **class** names, so `signatory` becomes the existing
`signedBy` and "Agreement" becomes "Contract". Extraction is offered the classes (with example
members) and properties (with how they are used) that already exist. A **schema map** (which class
links to which, by which property, over live facts) is kept current and used for route planning
and term reuse.

### 3.5 Spreadsheets at Sync

Spreadsheet and table rows are relational already, so Sync loads each row as an item with its
column values (e.g. "Project Phoenix – Kubernetes training, EUR 6,000, Tom Becker"). Prose stays
lazy (2026-11-16).

### 3.6 Tuning that differs from the spec's numbers

| Setting | Spec | v1 | Why |
| --- | --- | --- | --- |
| `RELEVANCE_FLOOR` | 0.5 | 0.35 default, 0.30 in your `.env` | Correct passages scored 0.30–0.48 with OpenAI embeddings |
| `SIMILARITY_THRESHOLD` | 0.75 | 0.55 default, 0.5 in your `.env` | At 0.75 no links were made; 0.5–0.55 gives sensible links |
| `EMBEDDING_MODEL` | text-embedding-3-small | text-embedding-3-large in your `.env` | Your choice |
| `LLM_REASONING_EFFORT_LIGHT` | (none) | `low` | Simple steps (matching, name checks) don't need high effort |
| `QUERY_MODE` | (none) | `hybrid` | `graph_first` keeps the spec's flow for comparison |
| LLM timeouts | (none) | 15 s light steps, 60 s answer steps, 1 retry | A hung call once took 192 s |

### 3.7 Chat-first UI and saved question views (2026-11-18)

- The chat fills the window. The graph pane (with the inspector) is hidden and **slides in only when
  an answer used graph facts or its question added new facts**; text-only answers leave it closed.
- It shows **only that question's highlights**: "Used for this answer" (blue) vs "New facts from this
  question" (orange). "Show whole graph" (off by default) brings back the layer buttons, Show stale and
  Include questions. Expand on click adds a node's neighbours; Back undoes. Close, split or maximise.
- Clicking a source, the SPARQL or "Show in graph" on **any** question, also earlier ones and after a
  reload, opens that question's single saved view with the clicked item emphasised.
- Each question's answer and view are saved under `DATA_DIR/questions/` (`GET /api/questions`,
  `GET /api/questions/{id}`). **Answering never reads them: no conversation memory** (your decision;
  every question is answered on its own). **Clear** deletes all saved questions and views; the graph
  and learned facts stay.
- A **"not in your files"** answer keeps the passages and facts the review checked before rejecting it;
  the graph shows them as a third highlight, **"Basis of the why"** (dotted violet), so you can see what
  the reason is based on. They are only shown, never stored as facts.
- The legend under the graph lists **only the highlight kinds present** in that question's view (used,
  new, basis of the why, clicked source).
- A **Graph** button in the top bar (and "Show graph" on the start screen) opens or closes the graph
  panel at any time; with no question selected it offers "Show whole graph".

### 3.8 Redesigned chat screen and suggested questions (2026-11-18)

- Larger type (15–16 px), calm light and dark themes, one accent colour; questions as bubbles, answers
  as cards with their status, graph-use tags and source cards (folder, file, quote); steps, SPARQL and
  timings folded away. The input box sits under the conversation with Send/Stop inside it.
- The top bar and start screen show the **real knowledge folder** (full path on hover), the number of
  files and the last Sync time.
- **Suggested questions come from your files**, not hard-coded: after a Sync that changed files, one
  light LLM call writes about 4 questions from file summaries and the most-mentioned names, in the
  files' language, cached in `DATA_DIR/suggestions.json`. With no files indexed, the start screen asks
  you to Sync. The start screen stays readable in short windows.

### 3.9 Optional tracing with self-hosted Langfuse (2026-11-17)

Off unless configured. When on, every question and Sync is one trace (understand, graph side, text
side, compose, review, background learning; Sync per file, similarity, tables, re-checks) and every
LLM and embedding call records model, effort, duration, tokens and cost. Langfuse runs locally in Docker
(`observability/`), so prompts and file text stay on this machine. `APP_ENV` tags traces as dev, preprod or
prod.

## 4. How well it works

Test set: `backend/eval/questions.json`, 37 questions about the 7 sample files with expected
answers: single facts, a conflict, lists, multi-step, synonyms, a typo, German, yes/no, why, code,
comparison, dates, connection, negation, summary, ambiguity, totals, end dates, and 5 questions the
files cannot answer. Runner: `cd backend && .venv/bin/python eval/run_eval.py --label <name>`
(live progress in `eval/results/<name>.progress.txt`; `eval/status.py` shows questions as they run).

| Version | Correct (of 37) | Median | Slowest |
| --- | --- | --- | --- |
| Graph-first (v1 spec flow), 19-question subset | 18 / 19 | 23 s cold, 17 s warm | 34 s |
| Graph-first + other session's additions, 18 new questions | 12 / 14 (+4 traps) | ~50 s when files are read | 101 s |
| **Hybrid, final, cold** (just after Sync) | **37 / 37** | **11.4 s** | 38 s |
| **Hybrid, final, warm** (graph has learned) | **36 / 37** (1 partial) | **14.1 s** | 54 s |

Answers citing graph facts rise from 8 (cold) to 16 (warm), so learning is working. Backend tests:
**106 passing** (`cd backend && .venv/bin/python -m pytest -q tests`). The 37-question scores above were
measured before tracing, the chat-first UI and the redesign, which do not change how answers are made.

## 5. Smaller deviations (storage level)

From the build logs; none changes behaviour you would notice.

- A stale or superseded fact's triple leaves its enrichment graph; its statement record stays in the meta graph.
- Statuses live in the meta graph; no status triple means live.
- An entity's type and label are written into every file that mentions it, so it survives when its first file is deleted.
- Re-checks never create entities.
- Literal values are drawn as small value nodes in the viewer.
- The viewer always loads the structure layer and hides it, to roll chunk edges up to files.

## 6. Known issues

| Issue | Seen in | Impact |
| --- | --- | --- |
| "What happens in March 2026?" (warm) named only one of two events | Final warm run | Incomplete answer, not wrong |
| Some answers differ between runs (France delivery, comparison) | Intermediate runs | Model judgement varies; final runs were right |
| The review once let a misreading through (Priya and Tom called Bluewave staff) | Intermediate run | Rare wrong sentence; not reproduced in final runs |
| Comparison and connection questions take 40–55 s | Final runs | Almost all of it is the query-writing step at high effort (kept high by your choice) |
| Tested only on 7 tidy sample files and questions we wrote | All runs | Real-folder quality is unknown |

## 7. Before production

| Priority | Step |
| --- | --- |
| Done | Under git: private repo `SameerR007/llm-wiki-personal` with three branches: `dev` (trying things), `preprod` (for testers), `main` (for customers, created when pre-prod is approved); tag `v1.0.0`. |
| Must | Run on a real folder (a few hundred files) with 30–50 real questions and expected answers, cold and warm; fix what breaks. |
| Must | Measure time and cost per question and per Sync on that folder. |
| Must, if shared | Login; keep it on localhost or behind a proxy; hide the raw SPARQL console from normal users; approve sending file text to the model provider. |
| Should | Run the test 3 times to measure answer stability; fix the March 2026 miss. |
| Should | Keep job state on disk (a restart loses running Syncs and learning); automatic graph backups. |
| Done | Tracing to see how every question and Sync runs (optional, self-hosted Langfuse). |

## 8. Base for v2

v2 starts from the hybrid flow as built. Proposed scope, in order; phase 2 of the spec stays a
separate track (you said it is a different thing), listed last for completeness.

1. **Production readiness**: everything in [§7](#7-before-production).
2. **Answer quality**: stability across runs; stronger review against misreadings; complete answers
   for date/time questions; a way for you to mark an answer wrong and feed that back.
3. **Scale**: entity matching by search instead of sending all labels; schema map and property lookup
   without full fact scans; a server vector store (LanceDB/Qdrant/pgvector) and, later, a server
   triple store; a persistent job queue.
4. **Ingest**: OCR and vision for scanned PDFs and images; better PDF heading detection; incremental
   handling of very large files.
5. **UX**: an "explain this answer" view (which facts, which passages, which route), Sync change report
   with links into the graph. (Chat-first screen, saved per-question views and timings are done in v1.)
6. **Spec phase 2 (separate track)**: checker LLM (synonym/duplicate merging, fact checking,
   promotion, retirement), backfill and class refinement, connectors (Jira, GitHub), access control
   per source.

Open decisions for v2:

| Decision | Options |
| --- | --- |
| Write a `spec-v2.md` now or after the real-folder pilot | Now (design first) / after the pilot (data first) |
| Keep `graph_first` mode | Keep for comparison / remove to simplify |
| Code-level checks when *storing* facts (quote and number match) | Keep (protects the graph) / move to model review like the answer step |
| Effort for query writing | High (current, your choice) / medium (faster, may be less accurate) |

## 9. Where things are

| Path | What |
| --- | --- |
| `backend/app/agent/hybrid.py` | Hybrid query flow, path search, background learning, change reports |
| `backend/app/agent/query.py` | Graph-first flow (v1 spec) and shared helpers |
| `backend/app/agent/extraction.py` | Retrieval, extraction, entity/property/class resolution, quote checks for stored facts |
| `backend/app/graph/schema_map.py` | Class-level schema map |
| `backend/app/history.py` | Saved questions and their graph views (never read when answering) |
| `backend/app/suggestions.py` | Suggested questions generated from the indexed files, cached per Sync |
| `backend/app/tracing.py`, `observability/` | Optional Langfuse tracing and the self-hosted Langfuse setup |
| `backend/app/ingest/sync.py` | Sync, preview, spreadsheet rows, change report |
| `backend/app/llm/tasks.py` | Every prompt |
| `backend/eval/` | Question set, runner, live status |
| `frontend/src/` | React UI: chat-first screen, graph pane with saved views, inspector, top bar |
| `README.md` | Setup, run, configuration, environments (dev / pre-prod / prod), tracing, testing |
| `knowledge_base/` | The 7 sample files |
| `data/` | Current graph and vectors (from the final test run) |
| `data-before-hybrid/`, `data-hybrid-first-try/`, `data-eval-*` | Earlier graphs kept from test runs; safe to delete when no longer needed |
