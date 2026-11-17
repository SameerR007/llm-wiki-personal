import { useEffect, useRef, useState } from 'react';
import { api, VIEW_LAYERS, type Enrichment, type FileInfo, type GEdge, type GNode, type Job, type SyncPreview } from '../api';
import { Modal } from '../components/Modal';
import { useApp } from '../store';

type Phase = 'loading' | 'preview' | 'running' | 'done' | 'failed';

/** Pull graph ids out of a job result, whatever shape the backend uses. */
function graphIdsFromResult(r: unknown): string[] {
  if (!r || typeof r !== 'object') return [];
  const o = r as Record<string, unknown>;
  const out: string[] = [];
  for (const k of ['graph_ids', 'graphs', 'enrichment_graphs', 'created_graphs']) {
    const v = o[k];
    if (Array.isArray(v)) out.push(...v.filter((x): x is string => typeof x === 'string'));
  }
  for (const k of ['graph_id', 'graph', 'enrichment_graph', 'created_graph']) {
    if (typeof o[k] === 'string') out.push(o[k] as string);
  }
  return [...new Set(out)];
}

/** Node IRIs and edge ids the backend reports as added by this sync (result.highlight). */
function highlightFromResult(r: unknown): { nodes: Set<string>; edges: Set<string> } {
  const h = r && typeof r === 'object' ? (r as Record<string, unknown>).highlight : undefined;
  const o = h && typeof h === 'object' ? (h as Record<string, unknown>) : {};
  const strs = (v: unknown) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);
  return { nodes: new Set(strs(o.nodes)), edges: new Set(strs(o.edges)) };
}

export function SyncModal({ onClose }: { onClose: () => void }) {
  const app = useApp();
  const [phase, setPhase] = useState<Phase>('loading');
  const [preview, setPreview] = useState<SyncPreview | null>(null);
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [picks, setPicks] = useState<Record<string, string>>({});
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [added, setAdded] = useState<{ nodes: number; edges: number; graphs: number } | null>(null);
  const [changes, setChanges] = useState<string[]>([]);
  const before = useRef<Set<string>>(new Set());
  const timer = useRef<number>();

  useEffect(() => {
    (async () => {
      try {
        const [p, f, en] = await Promise.all([api.syncPreview(), api.files().catch(() => []), api.enrichments().catch(() => [] as Enrichment[])]);
        before.current = new Set(en.map((e) => e.graph_id));
        setPreview(p);
        setFiles(f);
        const init: Record<string, string> = {};
        for (const n of p.new ?? []) if (n.suggested_predecessors?.length) init[n.path] = n.suggested_predecessors[0];
        setPicks(init);
        setPhase('preview');
      } catch (e) {
        setErr(String((e as Error).message ?? e));
        setPhase('failed');
      }
    })();
    return () => window.clearTimeout(timer.current);
  }, []);

  async function run() {
    setPhase('running');
    setErr(null);
    const nv = Object.fromEntries(Object.entries(picks).filter(([, v]) => v));
    try {
      const { job_id } = await api.syncRun(nv);
      const poll = async () => {
        try {
          const j = await api.job(job_id);
          setJob(j);
          if (j.status === 'running') {
            timer.current = window.setTimeout(poll, 700);
          } else if (j.status === 'done') {
            await highlightAdditions(j);
            setPhase('done');
          } else {
            setErr(j.message || 'Sync failed');
            setPhase('failed');
            app.refreshGraph();
          }
        } catch (e) {
          setErr(String((e as Error).message ?? e));
          setPhase('failed');
        }
      };
      poll();
    } catch (e) {
      setErr(String((e as Error).message ?? e));
      setPhase('failed');
    }
  }

  async function highlightAdditions(j: Job) {
    const res = (j.result ?? {}) as Record<string, unknown>;
    setChanges(Array.isArray(res.changes) ? (res.changes as unknown[]).filter((x): x is string => typeof x === 'string') : []);
    let ids = graphIdsFromResult(j.result);
    if (!ids.length) {
      // Fall back to the enrichments that appeared during this sync.
      const en = await api.enrichments().catch(() => [] as Enrichment[]);
      ids = en.filter((e) => e.kind === 'sync' && !before.current.has(e.graph_id)).map((e) => e.graph_id);
    }
    const nodes: GNode[] = [];
    const edges: GEdge[] = [];
    for (const id of ids) {
      try {
        const d = await api.enrichment(id);
        nodes.push(...(d.nodes ?? []));
        edges.push(...(d.edges ?? []));
      } catch {
        /* ignore one missing diff */
      }
    }
    // Also highlight what ingest itself added (new/changed files, new entities and their links),
    // which the backend lists in result.highlight rather than in an enrichment graph.
    const hl = highlightFromResult(j.result);
    if (hl.nodes.size || hl.edges.size) {
      try {
        const g = await api.graph({ include_stale: false, include_questions: false, layers: VIEW_LAYERS });
        const byId = new Map(g.nodes.map((n) => [n.id, n]));
        const keep = new Set(hl.nodes);
        // chunks of the files this sync ingested
        for (const e of g.edges) if (hl.nodes.has(e.source) && byId.get(e.target)?.kind === 'chunk') keep.add(e.target);
        const seenN = new Set(nodes.map((n) => n.id));
        for (const id of keep) {
          const n = byId.get(id);
          if (n && !seenN.has(id)) {
            nodes.push(n);
            seenN.add(id);
          }
        }
        const seenE = new Set(edges.map((e) => e.id));
        for (const e of g.edges) {
          if (seenE.has(e.id)) continue;
          if (hl.edges.has(e.id) || keep.has(e.source) || keep.has(e.target)) {
            edges.push(e);
            seenE.add(e.id);
          }
        }
      } catch {
        /* highlighting is best-effort */
      }
    }
    app.clearHighlight();
    if (nodes.length || edges.length) app.showAdditions('Sync', nodes, edges);
    setAdded({ nodes: nodes.length, edges: edges.length, graphs: ids.length });
    app.refreshGraph();
    app.refreshEnrichments();
  }

  const p = preview;
  const nothing = p && !p.new.length && !p.changed.length && !p.deleted.length;
  const running = phase === 'running';
  const pickable = files.filter((f) => !p?.new.some((n) => n.path === f.path));

  return (
    <Modal
      title="Sync"
      onClose={onClose}
      locked={running}
      footer={
        phase === 'preview' ? (
          <>
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button className="btn primary" onClick={run} disabled={!!nothing} autoFocus>
              Run sync
            </button>
          </>
        ) : phase === 'running' ? (
          <span className="hint">Sync is running; you can keep this open or wait.</span>
        ) : (
          <button className="btn primary" onClick={onClose} autoFocus>
            Close
          </button>
        )
      }
    >
      {phase === 'loading' && <div className="hint">Scanning files and comparing hashes (free, no LLM calls)…</div>}
      {p && phase === 'preview' && (
        <>
          <div className="stats">
            <Stat n={p.new.length} l="New" />
            <Stat n={p.changed.length} l="Changed" />
            <Stat n={p.deleted.length} l="Deleted" />
            <Stat n={p.unchanged} l="Unchanged" />
            <Stat n={`≈ ${p.estimated_llm_calls}`} l="LLM calls" />
          </div>
          {nothing && <div className="note">Everything is up to date. Nothing to sync.</div>}
          {p.new.length > 0 && (
            <section>
              <p className="sec-label">New files</p>
              <div className="hint" style={{ marginBottom: 6 }}>
                If a new file replaces an older one saved under a different name, pick it as “new version of”. It is then handled like a changed file (old facts can be superseded).
              </div>
              {p.new.map((n) => {
                const sugg = n.suggested_predecessors ?? [];
                const rest = pickable.map((f) => f.path).filter((x) => !sugg.includes(x));
                return (
                  <div className="file-row" key={n.path}>
                    <span className="mono" title={n.path}>
                      {n.path}
                    </span>
                    <select
                      aria-label={`New version of… for ${n.path}`}
                      value={picks[n.path] ?? ''}
                      onChange={(e) => setPicks((x) => ({ ...x, [n.path]: e.target.value }))}
                    >
                      <option value="">New version of… (none)</option>
                      {sugg.length > 0 && (
                        <optgroup label="Suggested">
                          {sugg.map((s) => (
                            <option key={s} value={s}>
                              {s}
                            </option>
                          ))}
                        </optgroup>
                      )}
                      {rest.length > 0 && (
                        <optgroup label="Other files">
                          {rest.map((s) => (
                            <option key={s} value={s}>
                              {s}
                            </option>
                          ))}
                        </optgroup>
                      )}
                    </select>
                  </div>
                );
              })}
            </section>
          )}
          {p.changed.length > 0 && <FileList title="Changed (rebuilt, facts re-checked)" items={p.changed} />}
          {p.deleted.length > 0 && <FileList title="Deleted (marked removed, kept hidden)" items={p.deleted} />}
        </>
      )}
      {(phase === 'running' || phase === 'done') && (
        <section>
          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, marginBottom: 6 }}>
            <span>{phase === 'done' ? 'Sync finished' : job?.message || 'Starting…'}</span>
            <span>{Math.round((phase === 'done' ? 1 : job?.progress ?? 0) * 100)}%</span>
          </div>
          <div
            className="progress"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round((phase === 'done' ? 1 : job?.progress ?? 0) * 100)}
          >
            <div style={{ width: `${(phase === 'done' ? 1 : job?.progress ?? 0) * 100}%` }} />
          </div>
        </section>
      )}
      {phase === 'done' && added && (
        <div className="note" style={{ background: 'var(--accent-soft)' }}>
          {added.nodes || added.edges
            ? `Added ${added.nodes} nodes and ${added.edges} edges. They are highlighted in the graph.`
            : 'Sync finished. Nothing new to highlight.'}
        </div>
      )}
      {phase === 'done' && changes.length > 0 && (
        <section>
          <p className="sec-label">What this sync changed in what the graph already knew</p>
          <ul className="plain-list">
            {changes.slice(0, 60).map((c, i) => (
              <li key={i} style={c.startsWith('Conflict') ? { color: 'var(--danger, #c0392b)' } : undefined}>
                {c}
              </li>
            ))}
            {changes.length > 60 && <li>…and {changes.length - 60} more</li>}
          </ul>
        </section>
      )}
      {phase === 'failed' && <div className="err">Sync failed: {err}</div>}
    </Modal>
  );
}

function Stat({ n, l }: { n: number | string; l: string }) {
  return (
    <div className="stat">
      <div className="n">{n}</div>
      <div className="l">{l}</div>
    </div>
  );
}

function FileList({ title, items }: { title: string; items: string[] }) {
  return (
    <section>
      <p className="sec-label">{title}</p>
      <ul className="plain-list mono">
        {items.slice(0, 50).map((x) => (
          <li key={x}>{x}</li>
        ))}
        {items.length > 50 && <li>…and {items.length - 50} more</li>}
      </ul>
    </section>
  );
}
