import { useState } from 'react';
import { api, type SparqlResult } from '../api';
import { Cell } from '../components/Cell';
import { Modal } from '../components/Modal';

const DEFAULT = `PREFIX kg: <http://kg.local/ontology#>
PREFIX res: <http://kg.local/resource/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?s ?p ?o ?g WHERE {
  GRAPH ?g { ?s ?p ?o }
}
LIMIT 50`;

let lastQuery = DEFAULT;

export function SparqlModal({ onClose }: { onClose: () => void }) {
  const [q, setQ] = useState(lastQuery);
  const [res, setRes] = useState<SparqlResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ms, setMs] = useState<number | null>(null);

  async function run() {
    lastQuery = q;
    setBusy(true);
    setErr(null);
    const t0 = performance.now();
    try {
      setRes(await api.sparql(q));
      setMs(Math.round(performance.now() - t0));
    } catch (e) {
      setErr(String((e as Error).message ?? e));
      setRes(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="SPARQL console" onClose={onClose} wide>
      <div className="hint">Read-only. Sees every graph, including questions, meta and hidden items. Ctrl/⌘+Enter runs.</div>
      <label htmlFor="sparql-q" className="sr-only">
        SPARQL query
      </label>
      <textarea
        id="sparql-q"
        className="mono"
        rows={9}
        value={q}
        spellCheck={false}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            run();
          }
        }}
        autoFocus
      />
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <button className="btn primary" onClick={run} disabled={busy || !q.trim()}>
          {busy ? 'Running…' : 'Run'}
        </button>
        {res && 'rows' in res && (
          <span className="hint">
            {res.rows.length} rows{ms !== null ? ` · ${ms} ms` : ''}
          </span>
        )}
      </div>
      {err && <div className="err">{err}</div>}
      {res && 'boolean' in res && (
        <div>
          Result: <strong>{String(res.boolean)}</strong>
        </div>
      )}
      {res && 'rows' in res && (
        <div className="table-wrap" style={{ maxHeight: '45vh' }}>
          <table className="grid">
            <thead>
              <tr>
                {res.vars.map((v) => (
                  <th key={v}>?{v}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {res.rows.map((r, i) => (
                <tr key={i}>
                  {res.vars.map((v) => (
                    <td key={v}>
                      <Cell value={r[v]} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {res.rows.length === 0 && <div className="empty">No rows.</div>}
        </div>
      )}
    </Modal>
  );
}
