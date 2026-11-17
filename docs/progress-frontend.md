# Frontend progress

Build: `npm run build` passes (tsc --noEmit + vite build). Checked in a browser with
`VITE_MOCK=1`: all flows below rendered with no console errors.

## Features

- [x] **19 Chat pane** — Done
  - Send question (Enter sends, Shift+Enter newline, Stop button aborts the stream)
  - SSE over POST parsed incrementally; steps shown live (stage + message)
  - Answer with status (Answered / No data / Couldn't answer), text, result rows, sources (file, chunk link, quote)
  - Collapsible SPARQL panel, session history, "Show in graph" re-highlights a past answer
  - `triples` merged into the graph as new (pulse + accent); `used_facts` highlighted separately (blue)
- [x] **20 Graph viewer** — Done
  - Loads /api/graph; layer chips (structure, mentions, similarity, enrichments) + Classes toggle
  - Styling by kind (folder, file, chunk, entity coloured by class, class, question) and status
    (non-live greyed + dashed, pending dashed accent)
  - Show stale → include_stale; Include questions → include_questions (viewer only)
  - Query and Sync additions merged + pulsed; used facts highlighted; banner with counts
  - Click node → inspector + expand neighbours (toggle); click edge → evidence
  - Zoom in/out, fit, re-layout, collapse expansions, legend, find-node search
  - Scale: chunks hidden unless Structure is on (their edges roll up to file-level edges with counts);
    draft fcose quality above ~900 nodes; incremental layout of only new nodes. Tested at 3,300 nodes / 8,700 edges.
- [x] **21 Inspector and top bar** — Done
  - Inspector: kind, status, types, aliases, properties (graph + status), chunk text, incoming/outgoing,
    mentioned_in, receipts; file nodes get a "New version of…" picker (/api/files/new-version)
  - Edge view: receipts via /api/edge/evidence (per member edge when rolled up)
  - Enrichments timeline with Show / Accept / Reject; Review tab (queue) when Auto-accept is off or items pending
  - Top bar: health pill (offline mode / model / unreachable), Auto-accept toggle, Settings popover
    (similarity threshold, same-file links + threshold, other numeric/bool settings), Sync modal
    (counts, LLM estimate, new files with pre-filled "New version of…" picker, progress via /api/jobs, highlights additions),
    SPARQL console (results table, ASK boolean), Purge (counts by kind, optional date, backup checkbox, two-step confirm)
  - Light/dark theme via CSS variables (system/light/dark), three resizable panes

## Deviations

- The viewer always requests the `structure` layer from /api/graph (even when the Structure chip is off)
  so it can roll chunk-level mention/similarity edges up to their files; the structure layer is then hidden client-side.
- "Include questions" lives in the graph toolbar (next to Show stale), not the top bar.
- Sync additions: the contract doesn't say how a job reports what it created. The UI reads graph ids from
  `job.result` (`graph_ids` / `graph_id` / `graphs` …); if none, it diffs /api/enrichments before and after
  and uses the new `kind: "sync"` entries, then loads each via /api/enrichments/{graph_id}.
- Graph ids are passed URL-encoded as one path segment in /api/enrichments/{graph_id} (they may be full IRIs).
- Settings keys are matched case-insensitively (`auto_accept`, `similarity_threshold`, `same_file_links`,
  `same_file_threshold`); keys containing key/secret/token/password are never displayed.
- Added an extra SSE event type `{type:"error", message}` handling (shown in the chat) in case the backend sends one.

## Needs the user

- Nothing blocking. Real-mode check against the backend is pending until it runs on :8000.
