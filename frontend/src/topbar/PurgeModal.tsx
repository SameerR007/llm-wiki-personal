import { useEffect, useState } from 'react';
import { api, type PurgeCounts, type PurgeResult } from '../api';
import { Modal } from '../components/Modal';
import { useApp } from '../store';

const KINDS = ['stale', 'superseded', 'removed', 'orphaned', 'unused', 'rejected'];

export function PurgeModal({ onClose }: { onClose: () => void }) {
  const app = useApp();
  const [before, setBefore] = useState('');
  const [backup, setBackup] = useState(true);
  const [counts, setCounts] = useState<PurgeCounts | null>(null);
  const [loading, setLoading] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<PurgeResult | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // ISO timestamp at the end of the chosen day, so "before" includes that day.
  const beforeIso = before ? new Date(before + 'T23:59:59').toISOString() : undefined;

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setErr(null);
    setConfirming(false);
    api
      .purgePreview(beforeIso)
      .then((r) => alive && setCounts(r.counts ?? {}))
      .catch((e) => alive && setErr(String(e.message ?? e)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [beforeIso]);

  const total = counts ? Object.values(counts).reduce((a, b) => a + (Number(b) || 0), 0) : 0;
  const kinds = counts ? [...KINDS, ...Object.keys(counts).filter((k) => !KINDS.includes(k))] : KINDS;

  async function purge() {
    setRunning(true);
    setErr(null);
    try {
      const r = await api.purge(beforeIso, backup);
      setResult(r);
      app.refreshGraph();
      app.refreshEnrichments();
    } catch (e) {
      setErr(String((e as Error).message ?? e));
    } finally {
      setRunning(false);
    }
  }

  return (
    <Modal
      title="Purge hidden items"
      onClose={onClose}
      locked={running}
      footer={
        result ? (
          <button className="btn primary" onClick={onClose} autoFocus>
            Close
          </button>
        ) : (
          <>
            <button className="btn" onClick={onClose} disabled={running}>
              Cancel
            </button>
            {!confirming ? (
              <button className="btn danger" disabled={!total || loading} onClick={() => setConfirming(true)}>
                Purge {total || ''} items…
              </button>
            ) : (
              <button className="btn danger solid" disabled={running} onClick={purge}>
                {running ? 'Purging…' : `Yes, permanently delete ${total} items`}
              </button>
            )}
          </>
        )
      }
    >
      {!result && (
        <>
          <div className="hint">
            Permanently deletes stale, superseded, removed, orphaned, unused and rejected items. Live data is never touched. This is the one action that deletes anything.
          </div>
          <div style={{ display: 'flex', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
            <label className="toggle" style={{ fontSize: 13 }}>
              Only items hidden on or before
              <input type="date" value={before} onChange={(e) => setBefore(e.target.value)} />
            </label>
            {before && (
              <button className="btn small ghost" onClick={() => setBefore('')}>
                Any date
              </button>
            )}
          </div>
          <table className="grid" aria-busy={loading}>
            <thead>
              <tr>
                <th>Kind</th>
                <th style={{ textAlign: 'right' }}>Items</th>
              </tr>
            </thead>
            <tbody>
              {kinds.map((k) => (
                <tr key={k}>
                  <td>
                    <span className={`badge ${k}`}>{k}</span>
                  </td>
                  <td style={{ textAlign: 'right' }}>{loading ? '…' : counts?.[k] ?? 0}</td>
                </tr>
              ))}
              <tr>
                <td>
                  <strong>Total</strong>
                </td>
                <td style={{ textAlign: 'right' }}>
                  <strong>{loading ? '…' : total}</strong>
                </td>
              </tr>
            </tbody>
          </table>
          <label className="toggle" style={{ fontSize: 13 }}>
            <input type="checkbox" checked={backup} onChange={(e) => setBackup(e.target.checked)} />
            Export a backup before purging (recommended)
          </label>
          {confirming && (
            <div className="note" style={{ background: 'var(--danger-soft)' }} role="alert">
              This cannot be undone{backup ? ' except by restoring the backup' : ''}. {total} items will be deleted.
            </div>
          )}
        </>
      )}
      {result && (
        <>
          <div className="note" style={{ background: 'var(--ok-soft)' }}>
            Purged {Object.values(result.deleted ?? {}).reduce((a, b) => a + (Number(b) || 0), 0)} items.
          </div>
          <ul className="plain-list">
            {Object.entries(result.deleted ?? {}).map(([k, v]) => (
              <li key={k}>
                {k}: {v}
              </li>
            ))}
          </ul>
          {result.backup_path && (
            <div>
              Backup: <span className="mono">{result.backup_path}</span>
            </div>
          )}
        </>
      )}
      {err && <div className="err">{err}</div>}
    </Modal>
  );
}
