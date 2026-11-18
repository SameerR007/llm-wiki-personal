import { useEffect, useState } from 'react';
import { api, type Enrichment, type FileInfo, type GEdge, type NodeDetail, type Receipt } from '../api';
import { shortGraph, shortIri, tail } from '../api/iri';
import { useApp } from '../store';
import { EnrichmentList } from './Enrichments';

export function Inspector() {
  const app = useApp();
  const tab = app.inspector.tab;
  const setTab = app.setInspectorTab;
  const [queue, setQueue] = useState<Enrichment[]>([]);
  const autoAccept = app.settings?.auto_accept !== false;

  useEffect(() => {
    api
      .reviewQueue()
      .then(setQueue)
      .catch(() => setQueue([]));
  }, [app.enrichVersion, app.graphVersion]);

  const showReview = !autoAccept || queue.length > 0;

  return (
    <>
      <div className="tabs" role="tablist" aria-label="Inspector">
        <button role="tab" aria-selected={tab === 'details'} onClick={() => setTab('details')}>
          Inspector
        </button>
        <button role="tab" aria-selected={tab === 'enrichments'} onClick={() => setTab('enrichments')}>
          Enrichments
        </button>
        {showReview && (
          <button role="tab" aria-selected={tab === 'review'} onClick={() => setTab('review')}>
            Review{queue.length ? ` (${queue.length})` : ''}
          </button>
        )}
        <button className="tab-close" onClick={app.closeInspector} aria-label="Close details" title="Close details">
          ✕
        </button>
      </div>
      <div className="pane-body" role="tabpanel">
        {tab === 'details' && <Details />}
        {tab === 'enrichments' && <EnrichmentList source="all" />}
        {tab === 'review' && (
          <>
            {!autoAccept && (
              <div className="note" style={{ margin: '12px 12px 0' }}>
                Auto-accept is off. New facts, entities and terms wait here and stay out of other answers until you accept them.
              </div>
            )}
            <EnrichmentList source="queue" />
          </>
        )}
      </div>
    </>
  );
}

function Details() {
  const { selection } = useApp();
  if (!selection)
    return (
      <div className="empty">
        Click a node or edge in the graph, or a source under an answer, to inspect it. An edge shows the quotes (receipts) it came from.
      </div>
    );
  if (selection.type === 'node') return <NodeView iri={selection.iri} />;
  return <EdgeView edge={selection.edge} members={selection.members ?? [selection.edge]} />;
}

function IriLink({ iri, label }: { iri: string; label?: string }) {
  const app = useApp();
  return (
    <button className="linkish" onClick={() => app.focusNode(iri)} title={iri}>
      {label ?? tail(iri)}
    </button>
  );
}

function StatusBadge({ status }: { status?: string }) {
  if (!status) return null;
  return <span className={`badge ${status}`}>{status === 'pending' ? 'pending review' : status}</span>;
}

function NodeView({ iri }: { iri: string }) {
  const app = useApp();
  const [d, setD] = useState<NodeDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setErr(null);
    api
      .node(iri)
      .then((x) => alive && setD(x))
      .catch((e) => alive && (setErr(String(e.message ?? e)), setD(null)));
    return () => {
      alive = false;
    };
  }, [iri, app.graphVersion]);

  if (err) return <div className="insp err">Couldn't load node: {err}</div>;
  if (!d || d.iri !== iri) return <div className="empty">Loading…</div>;
  const isNew = app.highlight?.newNodes.has(iri);

  return (
    <div className="insp">
      <div>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 4 }}>
          <span className="badge">{d.kind}</span>
          <StatusBadge status={d.status} />
          {isNew && <span className="badge new">new</span>}
        </div>
        <h3>{d.label || tail(d.iri)}</h3>
        <div className="iri">{d.iri}</div>
      </div>

      <dl className="kv">
        {d.types?.length > 0 && (
          <>
            <dt>Types</dt>
            <dd>{d.types.map((t) => shortIri(t)).join(', ')}</dd>
          </>
        )}
        {d.aliases?.length > 0 && (
          <>
            <dt>Aliases</dt>
            <dd>{d.aliases.join(', ')}</dd>
          </>
        )}
      </dl>

      {d.text !== undefined && d.text !== null && (
        <section>
          <p className="sec-label">Chunk text</p>
          <div className="chunk-text">{d.text}</div>
        </section>
      )}

      {d.properties?.length > 0 && (
        <section>
          <p className="sec-label">Properties</p>
          <table className="grid">
            <tbody>
              {d.properties.map((p, i) => (
                <tr key={i} style={p.status && p.status !== 'live' ? { opacity: 0.6 } : undefined}>
                  <td title={p.predicate} className="mono" style={{ width: '35%' }}>
                    {p.label || shortIri(p.predicate)}
                  </td>
                  <td>
                    {p.is_iri ? <IriLink iri={p.value} /> : p.value}{' '}
                    {p.status && p.status !== 'live' && <StatusBadge status={p.status} />}
                    {p.graph && (
                      <div className="hint mono" title={p.graph}>
                        {shortGraph(p.graph)}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <EdgeSection title="Outgoing" edges={d.outgoing ?? []} dir="out" />
      <EdgeSection title="Incoming" edges={d.incoming ?? []} dir="in" />

      {d.mentioned_in?.length > 0 && (
        <section>
          <p className="sec-label">Mentioned in ({d.mentioned_in.length})</p>
          <ul className="edge-list">
            {d.mentioned_in.map((m, i) => (
              <li key={i}>
                <IriLink iri={m.chunk} />
                <span className="hint">{m.file ? (m.file.startsWith('http') ? tail(m.file) : m.file) : ''}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {d.receipts?.length > 0 && (
        <section>
          <p className="sec-label">Receipts ({d.receipts.length})</p>
          <Receipts receipts={d.receipts} />
        </section>
      )}

      {d.kind === 'file' && <NewVersionPicker iri={d.iri} label={d.label} />}
    </div>
  );
}

function EdgeSection({ title, edges, dir }: { title: string; edges: GEdge[]; dir: 'in' | 'out' }) {
  const app = useApp();
  const [all, setAll] = useState(false);
  if (!edges.length) return null;
  const shown = all ? edges : edges.slice(0, 25);
  return (
    <section>
      <p className="sec-label">
        {title} ({edges.length})
      </p>
      <ul className="edge-list">
        {shown.map((e) => (
          <li key={e.id + dir} style={e.status !== 'live' && e.status !== 'pending' ? { opacity: 0.55 } : undefined}>
            <button className="linkish pred" onClick={() => app.select({ type: 'edge', edge: e })} title={`${e.predicate} — show evidence`}>
              {e.label || shortIri(e.predicate)}
            </button>
            <span className="hint">{dir === 'out' ? '→' : '←'}</span>
            <IriLink iri={dir === 'out' ? e.target : e.source} />
            {e.status !== 'live' && <StatusBadge status={String(e.status)} />}
            {e.score !== undefined && e.score !== null && <span className="hint">{Number(e.score).toFixed(2)}</span>}
          </li>
        ))}
      </ul>
      {edges.length > shown.length && (
        <button className="btn small ghost" onClick={() => setAll(true)}>
          Show all {edges.length}
        </button>
      )}
    </section>
  );
}

function Receipts({ receipts }: { receipts: Receipt[] }) {
  return (
    <ul className="sources">
      {receipts.map((r, i) => (
        <li className="source" key={i} style={r.status && r.status !== 'live' ? { opacity: 0.65, borderLeftStyle: 'dashed' } : undefined}>
          <div className="quote">“{r.quote}”</div>
          <div className="where">
            {r.file ? (r.file.startsWith('http') ? tail(r.file) : r.file) : '(unknown file)'} · <IriLink iri={r.chunk} />{' '}
            {r.status && r.status !== 'live' && <StatusBadge status={r.status} />}
          </div>
        </li>
      ))}
    </ul>
  );
}

function EdgeView({ edge, members }: { edge: GEdge; members: GEdge[] }) {
  const app = useApp();
  const [ev, setEv] = useState<{ edge: GEdge; receipts: Receipt[] }[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setEv(null);
    setErr(null);
    const list = members.slice(0, 12);
    Promise.all(list.map((m) => api.edgeEvidence(m.source, m.predicate, m.target).then((r) => ({ edge: m, receipts: r.receipts ?? [] }))))
      .then((x) => alive && setEv(x))
      .catch((e) => alive && setErr(String(e.message ?? e)));
    return () => {
      alive = false;
    };
  }, [edge.id, members]);

  const rolled = members.length > 1;
  return (
    <div className="insp">
      <div>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 4 }}>
          <span className="badge">edge · {edge.layer}</span>
          <StatusBadge status={String(edge.status)} />
          {app.highlight?.newEdges.has(edge.id) && <span className="badge new">new</span>}
          {app.highlight?.used.has(edge.id) && <span className="badge used">used</span>}
        </div>
        <h3 className="mono" style={{ fontSize: 14 }}>
          {edge.label || shortIri(edge.predicate)}
        </h3>
        <div className="iri">{edge.predicate}</div>
      </div>
      {rolled && <div className="note">{members.length} chunk-level links rolled up into this file-level edge (Structure layer is off).</div>}
      <dl className="kv">
        <dt>Subject</dt>
        <dd>
          <IriLink iri={edge.source} />
        </dd>
        <dt>Object</dt>
        <dd>
          <IriLink iri={edge.target} />
        </dd>
        <dt>Graph</dt>
        <dd className="mono" title={edge.graph}>
          {shortGraph(edge.graph || '')}
        </dd>
        {edge.score !== undefined && edge.score !== null && (
          <>
            <dt>Score</dt>
            <dd>{Number(edge.score).toFixed(3)}</dd>
          </>
        )}
      </dl>
      <section>
        <p className="sec-label">Evidence</p>
        {err && <div className="err">{err}</div>}
        {!ev && !err && <div className="hint">Loading receipts…</div>}
        {ev &&
          ev.map((x, i) => (
            <div key={i} style={{ marginBottom: 8 }}>
              {rolled && (
                <div className="hint mono">
                  {tail(x.edge.source)} → {tail(x.edge.target)}
                  {x.edge.score !== undefined && ` (${Number(x.edge.score).toFixed(2)})`}
                </div>
              )}
              {x.receipts.length ? (
                <Receipts receipts={x.receipts} />
              ) : (
                <div className="hint">
                  {edge.layer === 'similarity'
                    ? 'Similarity links come from embeddings; they have a score, not a quote.'
                    : edge.layer === 'structure' || edge.layer === 'mentions'
                      ? 'Recorded at ingest; no quote receipt.'
                      : 'No receipts for this edge.'}
                </div>
              )}
            </div>
          ))}
        {members.length > 12 && <div className="hint">Showing evidence for 12 of {members.length} links.</div>}
      </section>
    </div>
  );
}

function NewVersionPicker({ iri, label }: { iri: string; label: string }) {
  const app = useApp();
  const [files, setFiles] = useState<FileInfo[] | null>(null);
  const [old, setOld] = useState('');
  const [busy, setBusy] = useState(false);
  const self = files?.find((f) => f.iri === iri);

  useEffect(() => {
    api
      .files()
      .then(setFiles)
      .catch(() => setFiles([]));
  }, [iri]);

  if (!files) return null;
  const others = files.filter((f) => f.iri !== iri);
  return (
    <section>
      <p className="sec-label">New version of…</p>
      <div className="hint" style={{ marginBottom: 6 }}>
        If {label} replaces an older file saved under another name, mark it here. It is then handled like a changed file on the next Sync.
      </div>
      <div style={{ display: 'flex', gap: 6 }}>
        <label htmlFor="nv-pick" className="sr-only">
          Older file
        </label>
        <select id="nv-pick" value={old} onChange={(e) => setOld(e.target.value)} style={{ flex: 1, minWidth: 0 }}>
          <option value="">— choose the older file —</option>
          {others.map((f) => (
            <option key={f.iri} value={f.path}>
              {f.path}
              {f.status !== 'live' ? ` (${f.status})` : ''}
            </option>
          ))}
        </select>
        <button
          className="btn"
          disabled={!old || busy || !self}
          onClick={async () => {
            if (!self) return;
            setBusy(true);
            try {
              await api.newVersion(self.path, old);
              app.notify(`Marked ${self.path} as a new version of ${old}.`);
              app.refreshGraph();
            } catch (e) {
              app.notify(`Failed: ${(e as Error).message}`, 'error');
            } finally {
              setBusy(false);
            }
          }}
        >
          Mark
        </button>
      </div>
    </section>
  );
}
