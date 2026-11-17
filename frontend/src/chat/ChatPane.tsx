import { useEffect, useRef, useState } from 'react';
import { api, type AnswerStatus, type GEdge, type GNode, type QueryEvent, type Receipt } from '../api';
import { shortGraph, tail } from '../api/iri';
import { useApp } from '../store';
import { Cell } from '../components/Cell';

interface Turn {
  id: number;
  question: string;
  steps: { stage: string; message: string }[];
  sparql: string[];
  triples?: { graph_id: string; nodes: GNode[]; edges: GEdge[] };
  answer?: {
    status: AnswerStatus;
    text: string;
    rows?: Record<string, unknown>[];
    sources: Receipt[];
    used_facts: GEdge[];
    created_graph?: string | null;
    reason?: string;
    missing?: string;
    timings?: Record<string, number>;
  };
  learn?: { state: 'running' | 'done' | 'failed'; created?: number; reused?: number; changes?: string[]; note?: string; graph_id?: string | null };
  state: 'running' | 'done' | 'error' | 'cancelled';
  error?: string;
}

const STATUS_LABEL: Record<AnswerStatus, string> = {
  answered: 'Answered',
  partial: 'Partly stated',
  no_data: 'Not in your files',
  failed: "Couldn't answer",
};

const EXAMPLES = [
  'Who provides cloud hosting for Project Phoenix, and what does it cost?',
  'Which contracts did Maria Lopez sign?',
  'What does Deloitte charge us?',
];

let nextId = 1;

export function ChatPane() {
  const app = useApp();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState('');
  const abortRef = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const running = turns.some((t) => t.state === 'running');

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns]);

  const update = (id: number, f: (t: Turn) => Turn) => setTurns((ts) => ts.map((t) => (t.id === id ? f(t) : t)));

  async function ask(question: string) {
    const q = question.trim();
    if (!q || running) return;
    const id = nextId++;
    setTurns((ts) => [...ts, { id, question: q, steps: [], sparql: [], state: 'running' }]);
    setInput('');
    app.clearHighlight();
    const ac = new AbortController();
    abortRef.current = ac;
    let gotAnswer = false;
    const label = `Query: ${q.length > 48 ? q.slice(0, 46) + '…' : q}`;
    const onEvent = (e: QueryEvent) => {
      switch (e.type) {
        case 'step':
          update(id, (t) => ({ ...t, steps: [...t.steps, { stage: e.stage, message: e.message }] }));
          break;
        case 'sparql':
          update(id, (t) => ({ ...t, sparql: [...t.sparql, e.query] }));
          break;
        case 'triples':
          update(id, (t) => ({ ...t, triples: { graph_id: e.graph_id, nodes: e.nodes, edges: e.edges } }));
          app.showAdditions(label, e.nodes ?? [], e.edges ?? []);
          break;
        case 'answer':
          gotAnswer = true;
          update(id, (t) => ({
            ...t,
            answer: {
              status: e.status,
              text: e.text,
              rows: e.rows,
              sources: e.sources ?? [],
              used_facts: e.used_facts ?? [],
              created_graph: e.created_graph,
              reason: e.reason,
              missing: e.missing,
              timings: e.timings,
            },
          }));
          if (e.used_facts?.length) app.showUsed(e.used_facts, label);
          if (e.learn_job) followLearning(id, e.learn_job, label);
          break;
        case 'error':
          update(id, (t) => ({ ...t, state: 'error', error: e.message }));
          break;
        case 'done':
          update(id, (t) => (t.state === 'running' ? { ...t, state: 'done' } : t));
          break;
      }
    };
    try {
      await api.query(q, onEvent, ac.signal);
      update(id, (t) =>
        t.state === 'running'
          ? gotAnswer
            ? { ...t, state: 'done' }
            : { ...t, state: 'error', error: 'The stream ended without an answer.' }
          : t,
      );
    } catch (err) {
      const aborted = (err as Error).name === 'AbortError';
      update(id, (t) => ({ ...t, state: aborted ? 'cancelled' : 'error', error: aborted ? undefined : String((err as Error).message ?? err) }));
    } finally {
      abortRef.current = null;
      app.refreshEnrichments();
      app.refreshGraph();
      inputRef.current?.focus();
    }
  }

  /** The answer came first; the facts it used from the text are stored by a background job. */
  async function followLearning(id: number, jobId: string, label: string) {
    update(id, (t) => ({ ...t, learn: { state: 'running' } }));
    for (let i = 0; i < 600; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      let j;
      try {
        j = await api.job(jobId);
      } catch {
        continue;
      }
      if (j.status === 'running') continue;
      const r = (j.result ?? {}) as Record<string, unknown>;
      if (j.status !== 'done') {
        update(id, (t) => ({ ...t, learn: { state: 'failed', note: j.message } }));
        return;
      }
      const nodes = (r.nodes as GNode[]) ?? [];
      const edges = (r.edges as GEdge[]) ?? [];
      update(id, (t) => ({
        ...t,
        triples: nodes.length || edges.length ? { graph_id: String(r.graph_id ?? ''), nodes, edges } : t.triples,
        learn: {
          state: 'done',
          created: Number(r.created ?? 0),
          reused: Number(r.reused ?? 0),
          changes: (r.changes as string[]) ?? [],
          note: r.note as string | undefined,
          graph_id: (r.graph_id as string) ?? null,
        },
      }));
      if (nodes.length || edges.length) app.showAdditions(`${label} (learned)`, nodes, edges);
      app.refreshGraph();
      app.refreshEnrichments();
      return;
    }
  }

  function reshow(t: Turn) {
    const label = `Query: ${t.question.length > 48 ? t.question.slice(0, 46) + '…' : t.question}`;
    app.clearHighlight();
    if (t.triples) app.showAdditions(label, t.triples.nodes, t.triples.edges);
    if (t.answer?.used_facts.length) app.showUsed(t.answer.used_facts, label);
  }

  return (
    <>
      <div className="pane-header">
        <h2>Chat</h2>
        <span className="spacer" />
        {turns.length > 0 && (
          <button className="btn small ghost" onClick={() => setTurns([])} disabled={running} title="Clear this session's history">
            Clear
          </button>
        )}
      </div>
      <div className="chat-log" ref={logRef} aria-live="polite" aria-label="Conversation">
        {turns.length === 0 && (
          <div className="chat-empty">
            <p>Ask a question about your knowledge base. Each step is shown as it runs, and what the answer adds or uses is highlighted in the graph.</p>
            <p className="sec-label">Try</p>
            <ul>
              {EXAMPLES.map((x) => (
                <li key={x}>
                  <button onClick={() => ask(x)}>{x}</button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {turns.map((t) => (
          <TurnView key={t.id} turn={t} onReshow={() => reshow(t)} />
        ))}
      </div>
      <form
        className="chat-input"
        onSubmit={(e) => {
          e.preventDefault();
          ask(input);
        }}
      >
        <label htmlFor="chat-q" className="sr-only">
          Question
        </label>
        <textarea
          id="chat-q"
          ref={inputRef}
          rows={2}
          placeholder="Ask a question…  (Enter to send, Shift+Enter for a new line)"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              ask(input);
            }
          }}
        />
        {running ? (
          <button type="button" className="btn" onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button type="submit" className="btn primary" disabled={!input.trim()}>
            Send
          </button>
        )}
      </form>
    </>
  );
}

function TurnView({ turn: t, onReshow }: { turn: Turn; onReshow: () => void }) {
  const app = useApp();
  const a = t.answer;
  return (
    <div className="turn">
      <div className="q-bubble">{t.question}</div>
      {t.steps.length > 0 && (
        <details open={t.state === 'running' || !a}>
          <summary>
            {t.state === 'running' ? 'Working…' : `${t.steps.length} steps`}
            {t.triples && ` · ${t.triples.nodes.length} new nodes, ${t.triples.edges.length} new edges`}
          </summary>
          <ol className="steps">
            {t.steps.map((s, i) => (
              <li key={i} className={t.state === 'running' && i === t.steps.length - 1 ? 'current' : ''}>
                <span className="stage">{s.stage}</span> {s.message}
              </li>
            ))}
          </ol>
        </details>
      )}
      {t.state === 'running' && t.steps.length === 0 && <div className="hint">Starting…</div>}
      {a && (
        <div className={`answer ${a.status}`}>
          <div className="answer-head">
            <span className={`badge ${a.status}`}>{STATUS_LABEL[a.status] ?? a.status}</span>
            {a.created_graph && (
              <span className="badge new" title={a.created_graph}>
                + {shortGraph(a.created_graph)}
              </span>
            )}
            {a.used_facts.length > 0 && <span className="badge used">{a.used_facts.length} facts used</span>}
            <span className="spacer" />
            {(t.triples || a.used_facts.length > 0) && (
              <button className="btn small ghost" onClick={onReshow} title="Highlight this answer's additions and used facts in the graph">
                Show in graph
              </button>
            )}
          </div>
          <div className="answer-text">{a.text}</div>
          {a.status === 'no_data' && a.reason && <div className="hint">Why: {a.reason}</div>}
          {a.timings?.total != null && (
            <div className="hint" title={Object.entries(a.timings).map(([k, v]) => `${k}: ${v}s`).join(', ')}>
              Took {a.timings.total}s
              {a.timings.graph != null && ` · graph ${a.timings.graph}s, text ${a.timings.text}s, answer ${a.timings.compose ?? 0}s`}
            </div>
          )}
          {t.learn && <LearnStatus learn={t.learn} />}
          {a.rows && a.rows.length > 0 && <RowsTable rows={a.rows} />}
          {a.sources.length > 0 && (
            <div>
              <p className="sec-label">Sources</p>
              <ul className="sources">
                {a.sources.map((s, i) => (
                  <li key={i} className="source">
                    <div className="quote">“{s.quote}”</div>
                    <div className="where">
                      {s.file || '(unknown file)'} ·{' '}
                      <button className="linkish" onClick={() => app.focusNode(s.chunk)} title={s.chunk}>
                        {tail(s.chunk)}
                      </button>
                      {s.status && s.status !== 'live' && (
                        <>
                          {' '}
                          <span className={`badge ${s.status}`}>{s.status === 'pending' ? 'pending review' : s.status}</span>
                        </>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {t.sparql.length > 0 && (
        <details>
          <summary>SPARQL ({t.sparql.length})</summary>
          {t.sparql.map((q, i) => (
            <pre className="code" key={i}>
              {q}
            </pre>
          ))}
        </details>
      )}
      {t.state === 'error' && (
        <div className="answer error">
          <span className="badge error">Error</span>
          <div className="err">{t.error}</div>
        </div>
      )}
      {t.state === 'cancelled' && <div className="hint">Stopped.</div>}
    </div>
  );
}

function RowsTable({ rows }: { rows: Record<string, unknown>[] }) {
  const vars = Array.from(new Set(rows.flatMap((r) => Object.keys(r))));
  return (
    <details>
      <summary>Result rows ({rows.length})</summary>
      <div className="table-wrap" style={{ maxHeight: 200, marginTop: 6 }}>
        <table className="grid">
          <thead>
            <tr>
              {vars.map((v) => (
                <th key={v}>{v}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                {vars.map((v) => (
                  <td key={v}>
                    <Cell value={r[v]} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}



function LearnStatus({ learn }: { learn: NonNullable<Turn['learn']> }) {
  if (learn.state === 'running') return <div className="hint">Storing new facts from the cited passages in the background…</div>;
  if (learn.state === 'failed') return <div className="hint">Storing facts failed{learn.note ? `: ${learn.note}` : ''}.</div>;
  const changes = learn.changes ?? [];
  if (!learn.created && !changes.length) return <div className="hint">Nothing new to store{learn.note ? ` (${learn.note})` : ''}.</div>;
  return (
    <details className="learned">
      <summary>
        Learned {learn.created ?? 0} new fact{learn.created === 1 ? '' : 's'}
        {learn.reused ? `, more evidence for ${learn.reused}` : ''}
      </summary>
      <ul className="plain-list">
        {changes.slice(0, 30).map((c, i) => (
          <li key={i} className={c.startsWith('Conflict') ? 'conflict' : ''}>
            {c}
          </li>
        ))}
      </ul>
    </details>
  );
}
