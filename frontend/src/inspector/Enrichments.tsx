import { useEffect, useState } from 'react';
import { api, type Enrichment } from '../api';
import { shortGraph } from '../api/iri';
import { useApp } from '../store';

const fmt = (iso: string) => {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
};

/** Enrichments timeline (all named graphs) or the review queue (pending only). */
export function EnrichmentList({ source }: { source: 'all' | 'queue' }) {
  const app = useApp();
  const [items, setItems] = useState<Enrichment[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [active, setActive] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setErr(null);
    (source === 'all' ? api.enrichments() : api.reviewQueue())
      .then((x) => alive && setItems([...x].sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))))
      .catch((e) => alive && setErr(String(e.message ?? e)));
    return () => {
      alive = false;
    };
  }, [source, app.enrichVersion, app.graphVersion]);

  async function show(en: Enrichment) {
    try {
      const d = await api.enrichment(en.graph_id);
      const label = en.kind === 'sync' ? `Sync ${fmt(en.created_at)}` : `Query: ${en.question ?? shortGraph(en.graph_id)}`;
      app.clearHighlight();
      app.showAdditions(label, d.nodes ?? [], d.edges ?? []);
      setActive(en.graph_id);
    } catch (e) {
      app.notify(`Couldn't load ${shortGraph(en.graph_id)}: ${(e as Error).message}`, 'error');
    }
  }

  async function review(en: Enrichment, verdict: 'accept' | 'reject') {
    setBusy(en.graph_id);
    try {
      await (verdict === 'accept' ? api.accept(en.graph_id) : api.reject(en.graph_id));
      app.notify(`${verdict === 'accept' ? 'Accepted' : 'Rejected'} ${shortGraph(en.graph_id)}.`);
      app.refreshEnrichments();
      app.refreshGraph();
    } catch (e) {
      app.notify(`Couldn't ${verdict}: ${(e as Error).message}`, 'error');
    } finally {
      setBusy(null);
    }
  }

  async function acceptAll() {
    if (!items) return;
    for (const en of items) await review(en, 'accept');
  }

  if (err) return <div className="empty err">Couldn't load: {err}</div>;
  if (!items) return <div className="empty">Loading…</div>;
  if (!items.length)
    return (
      <div className="empty">
        {source === 'queue' ? 'Nothing waiting for review.' : 'No enrichments yet. Ask a question or run Sync; each one adds a named graph here.'}
      </div>
    );

  return (
    <>
      {source === 'queue' && items.length > 1 && (
        <div style={{ padding: '12px 12px 0', display: 'flex' }}>
          <span className="spacer" />
          <button className="btn small" onClick={acceptAll} disabled={!!busy}>
            Accept all ({items.length})
          </button>
        </div>
      )}
      <ol className="timeline" aria-label={source === 'queue' ? 'Review queue' : 'Enrichments timeline'}>
        {items.map((en) => (
          <li key={en.graph_id} className={`tl-item${active === en.graph_id ? ' active' : ''}`}>
            <div className="meta">
              <span className="badge">{en.kind}</span>
              <span className={`badge ${en.review_status}`}>{en.review_status === 'pending' ? 'pending review' : en.review_status}</span>
              <span>{fmt(en.created_at)}</span>
              <span>· {en.triple_count} triples</span>
            </div>
            <div className="title">{en.kind === 'query' ? en.question || '(question)' : 'Sync'}</div>
            <div className="hint mono" title={en.graph_id}>
              {shortGraph(en.graph_id)}
            </div>
            <div className="actions">
              <button className="btn small" onClick={() => show(en)} title="Highlight what this graph added">
                Show
              </button>
              <span className="spacer" />
              {en.review_status !== 'accepted' && (
                <button className="btn small" onClick={() => review(en, 'accept')} disabled={busy === en.graph_id}>
                  Accept
                </button>
              )}
              {en.review_status !== 'rejected' && (
                <button className="btn small danger" onClick={() => review(en, 'reject')} disabled={busy === en.graph_id}>
                  Reject
                </button>
              )}
            </div>
          </li>
        ))}
      </ol>
    </>
  );
}
