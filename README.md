# llm-wiki-personal: a knowledge graph from your files (v1)

Point it at a folder of your files. It builds a knowledge graph of them on your machine, and you
ask questions in plain language. Answers come from the graph and the files together, every
answer shows the quotes it is based on, and it says "not in your files" when that is the truth.
Everything the AI adds to the graph is highlighted so you can check it.

- Files stay in your folder; nothing is uploaded to a website. File text is sent to the LLM
  provider you configure (OpenAI or any OpenAI-compatible endpoint) when you Sync or ask.
- Runs locally: a Python backend and a web UI in your browser.

Design: [`docs/spec-v1.md`](docs/spec-v1.md) · What v1 built and why it differs:
[`docs/v1-summary.md`](docs/v1-summary.md) · API contract: [`docs/IMPLEMENTATION.md`](docs/IMPLEMENTATION.md)

---

## Features in v1

**Building the graph (Sync)**
- Manual **Sync** with a free preview: new, changed and deleted files, and the estimated number of
  LLM calls, before anything runs. Only the difference is processed.
- Every file becomes a node in its folder hierarchy, with a summary and its text split into
  chunks along headings, slides, sheet blocks or functions.
- Named things (people, companies, projects, places, technologies) are found in each file and
  matched against what the graph already has, so the same company is one node across files.
- **Similarity links** connect passages in different files that are about the same thing.
- **Spreadsheet rows** are loaded as items with their column values.
- Changed files are re-checked fact by fact; deleted files are hidden, not erased.
- A **change report** after each Sync: new information about existing things, conflicts,
  extra evidence, facts no longer supported.
- Supported files: Markdown, text, code, PDF (text-based), Word, Excel, CSV, PowerPoint, HTML,
  JSON, YAML.

**Asking questions**
- The graph and the text are searched **in parallel**; the kind of question decides which leads
  (facts, lists, comparisons, "not" questions and connections: graph; why, how and summaries: text).
- Links between things are followed only when the question needs them, as far as needed.
- Answers can **calculate** from stated values and show the working
  (`EUR 48,000 + EUR 6,000 = EUR 54,000`).
- An independent **review** checks every answer against the full text it cites before it is shown.
- Three outcomes: **Answered**, **Partly stated** (says what is missing) or
  **Not in your files** (with the reason). Questions built on a false premise get "not in your files".
- **Conflicts** between files are shown with both values and their sources, never silently resolved.
- The answer comes first; new facts from the passages it used are **learned in the background**
  and highlighted in the graph. Explanations and computed values are never stored as facts.
- Works across languages and wording (a German question, a typo, "finance chief" for CFO).

**Chat first, graph when it matters**
- A calm, readable chat (light and dark): questions on the right, answers as cards with a status
  (**Answered**, **Partly stated**, **Not in your files**), what the graph contributed, and source
  cards (file path + quote). Steps, SPARQL and timings are folded away under each answer.
- The top bar and the welcome screen show the folder being answered from (full path on hover),
  how many files are indexed and when the last Sync ran.
- The welcome screen suggests a few starter questions **generated from your own files** after each
  Sync (one light LLM call per Sync that changed files; cached in `DATA_DIR/suggestions.json`).
  Before the first Sync it asks you to Sync the folder instead.
- The chat fills the window. The graph slides in beside it only when an answer used facts from the
  graph or the question added new facts, and shows just those: **Used for this answer** (blue) and
  **New facts from this question** (orange). "Show whole graph" shows everything with the highlights on top.
- Click any source under an answer to see it in the graph (a passage with its file, or a fact with
  its quote). Expand a node's neighbours on click and go back. Split, maximise or close the graph pane.
- A **Graph** button in the top bar opens or closes the graph panel at any time. For a "not in your
  files" answer, **Show in graph** shows what the reason is based on (**Basis of the why**). The legend
  lists only the highlight kinds actually in the view.
- Every question's view is saved in the backend, so the chat history and each question's graph view
  survive a reload. Each question is still answered on its own (no conversation memory).

**Reviewing what the AI added**
- Graph view with layers (structure, mentions, similarity, enrichments, classes) when the whole
  graph is shown; new nodes and edges and the facts an answer used are highlighted.
- Inspector: node details, every fact with its quote and source file, conflicts.
- **Auto-accept** on (default): new facts are used right away and highlighted. Off: they wait in a
  review queue and are not used by other answers until you accept them.
- Accept or reject any enrichment; **Purge hidden** removes hidden items, with a backup first.
- Raw SPARQL console (read-only) for inspecting the graph.

**Quality tools**
- 37-question test set with expected answers, a runner, and live progress (see [Testing](#testing)).

---

## Requirements

- macOS or Linux
- Python 3.12 and [uv](https://docs.astral.sh/uv/) (creates the project-local Python environment)
- Node.js 18 or newer (for the web UI)
- An OpenAI API key, or another OpenAI-compatible endpoint; or offline mode for a demo without a key

Nothing is installed globally: Python packages go to `backend/.venv`, Node packages to
`frontend/node_modules`.

## Setup

```bash
git clone https://github.com/SameerR007/llm-wiki-personal.git
```

```bash
cd llm-wiki-personal
```

**Backend**

```bash
uv venv --python 3.12 backend/.venv
```

```bash
uv pip install --python backend/.venv/bin/python -r backend/requirements.txt
```

```bash
cp backend/.env.example backend/.env
```

Then open `backend/.env` and fill in at least:

| Setting | What to put |
| --- | --- |
| `LLM_API_KEY` | Your API key (never commit this file; it is git-ignored) |
| `LLM_MODEL` | The exact model id your key can use |
| `LLM_BASE_URL` | `https://api.openai.com/v1`, or your OpenAI-compatible endpoint |
| `KB_DIR` | The folder to index. Default `../knowledge_base` (7 sample files); use an absolute path for your own folder |

Leave `EMBEDDING_API_KEY` empty to reuse `LLM_API_KEY`. See [Configuration](#configuration) for
the rest.

**Frontend**

```bash
npm --prefix frontend install
```

## Run

Two terminals:

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8000
```

```bash
npm --prefix frontend run dev
```

Open <http://localhost:5173>. The top bar shows the model and the knowledge folder; if it says
offline or shows a problem, check `backend/.env`.

**First use**
1. Press **Sync**, look at the preview (files and estimated LLM calls), then **Run sync**.
2. Ask a question in the chat, or click one of the suggested questions (they are generated from
   your files after the Sync), for example "Which contracts did Maria Lopez sign?" with the sample files.
3. Watch the steps, the answer with its sources, and the highlighted additions in the graph.
   Click an edge to see the quote it came from.

**Demo without an API key:** set `LLM_PROVIDER=offline` and `EMBEDDING_PROVIDER=offline` in
`backend/.env`. Sync and the graph work with simple rules instead of a model; answers are basic.
Or run only the UI on built-in sample data: `npm --prefix frontend run dev:mock` (add `?mockEmpty=1` to
the URL for the empty welcome screen, `?mockEmpty=1&mockNoFiles=1` for the "press Sync" state).

## Configuration

All settings live in `backend/.env` (template: `backend/.env.example`). Settings marked *live* can
also be changed in the app under Settings, without a restart.

| Setting | Default | Meaning |
| --- | --- | --- |
| `KB_DIR` | `../knowledge_base` | Folder to index (relative paths are from `backend/`) |
| `DATA_DIR` | `../data` | Where the graph, vectors and logs are stored |
| `LLM_PROVIDER` | `openai` | `openai` (any OpenAI-compatible URL) or `offline` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | | Chat model endpoint, key and id |
| `LLM_REASONING_EFFORT` | `high` | Effort for extraction, query writing, answering, review |
| `LLM_REASONING_EFFORT_LIGHT` | `low` | Effort for simple steps (matching names, checks); empty = same as above |
| `EMBEDDING_PROVIDER`, `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` | `openai`, OpenAI URL, (LLM key), `text-embedding-3-small` | Embeddings. **Changing the model needs a fresh `DATA_DIR`** (vectors of different models don't mix) |
| `RELEVANCE_FLOOR` *(live)* | `0.35` | How close a passage must be to a question to be read |
| `SIMILARITY_THRESHOLD` *(live)* | `0.55` | How similar two passages must be to get a similarity link (applies to the next Sync) |
| `SAME_FILE_LINKS`, `SAME_FILE_THRESHOLD` *(live)* | `false`, `0.75` | Similarity links inside one file |
| `SEED_CHUNKS`, `CHUNKS_PER_FILE` *(live)* | `3`, `5` | How many passages a question starts from, and per file |
| `AUTO_ACCEPT` *(live)* | `true` | Use new facts right away (highlighted) or queue them for review |
| `QUERY_MODE` *(live)* | `hybrid` | `hybrid` (v1 default) or `graph_first` (the original spec flow) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `APP_ENV` | empty | Optional tracing, see [Tracing](#tracing-optional-self-hosted-langfuse). Off while any of the first three is empty |

## Environments: dev, pre-prod and prod

One repository, three branches, three separate running setups.

| | Branch | What it is for | Who uses it | Suggested ports |
| --- | --- | --- | --- | --- |
| **Dev** | `dev` | Trying things out; may be unstable | You, while building | backend 8002, UI 5175 |
| **Pre-prod** | `preprod` | A version to try before release | Your testers and colleagues | backend 8001, UI 5174 |
| **Prod** | `main` | What customers get | Customers | backend 8000, UI 5173 |

- **All work starts on `dev`.** When something is ready for others to try, `dev` is merged into
  `preprod`. When pre-prod is approved, `preprod` is merged into `main` and tagged (`v1.0.0`,
  `v1.1.0`, …); prod is updated to that tag. Changes only move forward: dev → preprod → main.
- Rolling back prod = checking out the previous tag.
- Each environment needs its **own** checkout (or folder), `backend/.env`, `DATA_DIR` and, ideally,
  its own API key, so experiments on dev never touch your testers' or customers' graph. Set
  `APP_ENV=dev`, `preprod` or `prod` so traces are tagged by environment.
- The UI's port and backend address come from `FRONTEND_PORT` and `BACKEND_URL`. Pre-prod, for
  example:

```bash
cd backend && .venv/bin/uvicorn app.main:app --port 8001
```

```bash
FRONTEND_PORT=5174 BACKEND_URL=http://localhost:8001 npm --prefix frontend run dev
```

## Tracing (optional, self-hosted Langfuse)

See how each question and each Sync actually ran: every step, every LLM call with its prompt, answer,
reasoning effort, duration and tokens. It uses [Langfuse](https://langfuse.com), run on your machine with
Docker. Without the settings below the app behaves exactly as before (and it also runs without the
`langfuse` package installed).

**1. Start Langfuse** (needs Docker; first start downloads the images, then about a minute):

```bash
./observability/langfuse.sh up
```

This creates `observability/.env` with random secrets the first time (git-ignored, never commit it), starts
the stack (`observability/docker-compose.yml`, Docker project `llm-wiki-langfuse`, data in Docker volumes)
and sets up an organisation, the project `llm-wiki-personal`, its API keys and a login user.
Open <http://localhost:3100>. The login is `admin@local.test`; the password is
`LANGFUSE_INIT_USER_PASSWORD` in `observability/.env` (or run `./observability/langfuse.sh login`).
Stop it with `./observability/langfuse.sh down` (data is kept); `status` shows the containers.

**2. Connect the backend**: put these 4 settings in `backend/.env` (or run
`./observability/langfuse.sh connect`, which adds the ones not set yet), then restart the backend:

| Setting | Value |
| --- | --- |
| `LANGFUSE_PUBLIC_KEY` | `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` from `observability/.env` (`pk-lf-…`) |
| `LANGFUSE_SECRET_KEY` | `LANGFUSE_INIT_PROJECT_SECRET_KEY` from `observability/.env` (`sk-lf-…`) |
| `LANGFUSE_HOST` | `http://localhost:3100` |
| `APP_ENV` | `preprod` or `prod`: the Langfuse environment and a tag on every trace |

The backend console then says `Tracing on: Langfuse at …`, and `GET /api/health` shows `"tracing": true`
(keys are never returned). Pre-prod and prod can share one Langfuse; filter by environment in the UI.

**What a question trace shows** (Langfuse → Tracing, trace name `question`):

```
question                 input: the question · output: answer text + status
├─ understand            shape, needs_links, names found, matched entities/classes
│  ├─ query_terms        (LLM call: prompt, JSON answer, effort, tokens, seconds)
│  └─ match
├─ graph_side            facts used as evidence, planned route, SPARQL, rows   ┐ run in
│  └─ write_sparql (+ explore_route when links are followed)                  │ parallel
├─ text_side             passages chosen (file, score, text)                   ┘
│  └─ embed              (the question's embedding)
├─ compose               sentences kept / dropped, cited facts and passages
│  └─ compose_answer
├─ review                verdict per sentence (ok + why), answers the question?
│  └─ check_answer
└─ learn                 background job after the answer: created / reused facts, changes
   └─ extract
```

Trace metadata and tags: outcome (`answered`, `partial`, `no_data`, `failed`), shape, needs_links, matched
entities, facts and passages cited, timings. A failed LLM call is marked as an error; an invalid-JSON
retry as a warning. A **Sync** is one trace `sync` with a span per file (`ingest`: chunks, entities, LLM
calls), `similarity`, `tables`, `recheck` and `remove`, and the change report as its output.

**Turn it off**: empty `LANGFUSE_PUBLIC_KEY` (or any of the three) in `backend/.env` and restart. Tracing
never blocks a question: traces are sent in the background, and if Langfuse is down those traces are
dropped (the console shows export warnings) and the app carries on.

**Privacy**: traces contain the full prompts, so they contain your file text, questions and answers. They
are stored only in the local Langfuse (Docker volumes on this machine; its ports listen on 127.0.0.1 only,
sign-up is off, usage telemetry is off). To delete all traces: `./observability/langfuse.sh wipe`.

## Testing

Unit tests (offline, no API calls, about 1 second):

```bash
cd backend && .venv/bin/python -m pytest -q tests
```

Question set against a running backend (uses your model, costs API calls). For a cold run, start
with an empty `DATA_DIR` and Sync first; run it again for the warm result:

```bash
cd backend && .venv/bin/python eval/run_eval.py --label mytest
```

Live progress: `backend/eval/results/mytest.progress.txt`, or

```bash
cd backend && .venv/bin/python eval/status.py
```

v1 results on the sample files: 37/37 cold and 36/37 warm, median 11–14 s per answer
(details in [`docs/v1-summary.md`](docs/v1-summary.md)).

## Project layout

```
backend/
  app/agent/       hybrid.py (answering), query.py (graph-first + helpers), extraction.py, describe.py
  app/graph/       store, facts, schema map, views, review, purge, vocabulary
  app/ingest/      sync, pipeline, chunking, similarity, re-checks, jobs
  app/llm/         tasks.py (every prompt), OpenAI-compatible and offline providers
  app/parsers/     one parser per file type
  app/api/         REST + SSE routes
  eval/            questions.json, run_eval.py, status.py
  app/tracing.py   optional Langfuse tracing (no-op when off)
  app/history.py   saved questions and their graph views (never read when answering)
  tests/           unit tests (offline)
frontend/src/      chat, graph (Cytoscape), inspector, top bar
knowledge_base/    7 sample files (a fictional company, Helios Analytics)
observability/     self-hosted Langfuse (docker compose + langfuse.sh)
docs/              spec-v1.md, v1-summary.md, IMPLEMENTATION.md, progress logs
data/              graph, vectors, logs (git-ignored, one per environment)
```

## Known limits in v1

- Tested on 7 sample files; quality on large real folders is not yet measured.
- Built for hundreds to a few thousand files; some steps send all entity names to the model.
- No login: anyone who can reach the ports can read everything. Keep it on localhost or behind a
  proxy when sharing.
- Background jobs live in memory; a restart loses a running Sync or learning step.
- Scanned PDFs and images are not read (no OCR yet).

The full list and the plan for v2 are in [`docs/v1-summary.md`](docs/v1-summary.md).
