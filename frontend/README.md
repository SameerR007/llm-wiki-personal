# Knowledge Graph — frontend

React + Vite + TypeScript, Cytoscape.js (fcose layout). No UI framework.
Three resizable panes: chat (left), graph (center), inspector (right), plus a top bar.

## Run

All commands run inside `frontend/`. Dependencies are local (`node_modules`), nothing global.

```bash
npm install

# Mock mode: no backend needed. Sample data + a fake SSE query stream.
npm run dev:mock          # same as: VITE_MOCK=1 npm run dev

# Real mode: talks to the FastAPI backend through the Vite proxy (/api -> http://localhost:8000)
#   start the backend first: cd backend && .venv/bin/uvicorn app.main:app --port 8000
npm run dev

npm run build             # type-check (tsc --noEmit) + production build
```

Open http://localhost:5173.

Mock extras: append `?mockScale=60` to the URL to generate ~750 files / ~2,500 chunks for
viewer scale testing. Mock questions: anything mentioning Phoenix/Acme runs the extraction
path (adds a contract, highlights it); "Which contracts did Maria Lopez sign?" afterwards is
answered from existing facts only; a question with no known names returns "no data"; a
question containing "fail" returns "couldn't answer".

## Layout

```
src/api/        types.ts (contract types), http.ts (REST + SSE-over-POST parser),
                mock.ts (in-memory mock backend), iri.ts (prefix helpers), index.ts (picks mock/real)
src/store.tsx   app state: layer toggles, selection, highlight (new / used), overlay of merged additions
src/chat/       ChatPane — streamed steps, answer, sources, SPARQL panel, session history
src/graph/      GraphPane (Cytoscape), view.ts (layer/status filtering, chunk roll-up), style.ts
src/inspector/  Inspector (node/edge details, receipts, new-version picker), Enrichments (timeline, review queue)
src/topbar/     TopBar (health, auto-accept, settings), SyncModal, SparqlModal, PurgeModal
```

## Manual test list (mock mode)

1. Page loads; health pill shows "Offline mode · offline (mock)"; graph draws files and entities.
2. Click an example question. Steps stream in; answer shows "Answered", 3 sources, a SPARQL panel;
   new nodes/edges pulse orange in the graph, used facts are blue; banner shows counts.
3. Click the new contract node: inspector shows types, properties, outgoing/incoming, receipts.
   Click an outgoing predicate: edge view shows its evidence quotes.
4. Ask "Which contracts did Maria Lopez sign?": answered without new triples, used facts highlighted.
5. Ask "What does Deloitte charge us?": "No data".
6. Sync: preview shows counts and LLM-call estimate; acme_contract_v2.pdf is pre-filled with a
   suggested predecessor. Run: progress bar, then the sync's additions are highlighted.
7. Turn off Auto-accept, ask about Phoenix: answer/sources marked "pending review"; Review tab
   appears with the graph; Accept moves it to accepted.
8. Enrichments tab: Show highlights a graph; Accept / Reject change its status.
9. Show stale: removed file, orphaned entity and rejected edge appear greyed/dashed.
10. Structure on: folders and chunks appear; off: chunk edges roll up into file-level edges.
11. SPARQL console runs and shows a table; Purge preview shows counts by kind, date filter, backup.
12. Theme button cycles system / light / dark; pane dividers drag (and move with arrow keys).
