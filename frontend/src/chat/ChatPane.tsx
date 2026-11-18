import { useEffect, useRef, useState } from 'react';
import { api, type AnswerPayload, type AnswerStatus, type GEdge, type GNode, type LearnResult, type QueryEvent, type QuestionRecord, type Receipt } from '../api';
import { shortGraph, tail } from '../api/iri';
import { useApp, type Emphasis, type GraphView } from '../store';
import { Cell } from '../components/Cell';

/** One question in the chat. Live turns start with a local key; `id` is the saved view's id from the backend. */
interface Turn {
  key: string;
  id?: string;
  question: string;
  askedAt: number;
  steps: { stage: string; message: string }[];
  sparql: string[];
  triples?: { graph_id: string; nodes: GNode[]; edges: GEdge[] } | null;
  answer?: AnswerPayload;
  learn?: LearnResult | null;
  /** pending: restored from the backend while it is still being answered elsewhere. */
  state: 'running' | 'pending' | 'done' | 'error' | 'cancelled';
  error?: string;
  restored?: boolean;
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
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`;

/** New nodes/edges a question added: its learning job's result, or (graph-first mode) its triples event. */
function addedOf(t: Turn): { nodes: GNode[]; edges: GEdge[] } {
  const nodes = new Map<string, GNode>();
  const edges = new Map<string, GEdge>();
  for (const n of t.triples?.nodes ?? []) nodes.set(n.id, n);
  for (const e of t.triples?.edges ?? []) edges.set(e.id, e);
  if (t.learn?.state === 'done') {
    for (const n of t.learn.nodes ?? []) nodes.set(n.id, n);
    for (const e of t.learn.edges ?? []) edges.set(e.id, e);
  }
  return { nodes: [...nodes.values()], edges: [...edges.values()] };
}

/** Facts the question added (learning job count; edges when the job does not say). */
function newFactCount(t: Turn): number {
  if (t.learn?.state === 'done' && t.learn.created) return t.learn.created;
  return addedOf(t).edges.length;
}

const citedChunks = (sources: Receipt[]) => {
  const seen = new Set<string>();
  const out: { chunk: string; file?: string | null }[] = [];
  for (const s of sources) {
    if (s.statement || !s.chunk || seen.has(s.chunk)) continue;
    seen.add(s.chunk);
    out.push({ chunk: s.chunk, file: s.file });
  }
  return out;
};

function viewOf(t: Turn, emphasis: Emphasis | null = null): Omit<GraphView, 'at'> {
  return {
    key: t.key,
    kind: 'question',
    label: t.question,
    used: t.answer?.used_facts ?? [],
    chunks: citedChunks(t.answer?.sources ?? []),
    added: addedOf(t),
    addedLabel: 'New facts from this question',
    emphasis,
  };
}

/** Does the graph matter for this answer (used graph facts, or the question added facts)? */
const graphMatters = (t: Turn) => (t.answer?.used_facts?.length ?? 0) > 0 || addedOf(t).edges.length + addedOf(t).nodes.length > 0;

function fromRecord(r: QuestionRecord): Turn {
  const state: Turn['state'] = r.answer ? 'done' : r.status === 'running' ? 'pending' : r.error ? 'error' : 'done';
  return {
    key: r.id,
    id: r.id,
    question: r.question,
    askedAt: Date.parse(r.asked_at) || 0,
    steps: r.steps ?? [],
    sparql: r.sparql ?? [],
    triples: r.triples ?? null,
    answer: r.answer ?? undefined,
    learn: r.learn ?? null,
    state,
    error: r.error ?? (r.answer || r.status === 'running' ? undefined : r.status === 'interrupted' ? 'The backend stopped before this question was answered.' : undefined),
    restored: true,
  };
}

export function ChatPane({ wide }: { wide: boolean }) {
  const app = useApp();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [input, setInput] = useState('');
  const abortRef = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const latestKey = useRef<string | null>(null);
  const turnsRef = useRef(turns);
  const running = turns.some((t) => t.state === 'running');

  // The ref is the source of truth so event handlers see their own updates right away.
  const commit = (ts: Turn[]) => {
    turnsRef.current = ts;
    setTurns(ts);
  };
  const current = (key: string) => turnsRef.current.find((t) => t.key === key);
  const update = (key: string, f: (t: Turn) => Turn): Turn | undefined => {
    commit(turnsRef.current.map((t) => (t.key === key ? f(t) : t)));
    return current(key);
  };

  // Restore the chat (and each question's saved view) from the backend.
  useEffect(() => {
    let alive = true;
    api
      .questions(50)
      .then((recs) => {
        if (!alive) return;
        const restored = recs.map(fromRecord);
        const ts = turnsRef.current;
        commit([...restored.filter((r) => !ts.some((t) => t.id === r.id)), ...ts]);
        for (const t of restored) if (t.state === 'pending' || t.learn?.state === 'running') followRecord(t.key);
      })
      .catch(() => {
        /* older backend without saved views: start empty */
      })
      .finally(() => alive && setLoadingHistory(false));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns.length, turns[turns.length - 1]?.answer, turns[turns.length - 1]?.steps.length]);

  /** Push a turn's (possibly grown) view to the graph pane if that turn is the one shown. */
  const refreshView = (key: string) => {
    const t = current(key);
    if (t) app.updateView(key, viewOf(t));
  };

  async function ask(question: string) {
    const q = question.trim();
    if (!q || running) return;
    const key = `local-${nextId++}`;
    const askedAt = Date.now();
    const turn: Turn = { key, question: q, askedAt, steps: [], sparql: [], state: 'running' };
    latestKey.current = key;
    commit([...turnsRef.current, turn]);
    setInput('');
    // The new question's view becomes the active one; the pane opens only when the graph matters.
    app.showView(viewOf(turn));
    const ac = new AbortController();
    abortRef.current = ac;
    let gotAnswer = false;
    const onEvent = (e: QueryEvent) => {
      switch (e.type) {
        case 'step':
          update(key, (t) => ({ ...t, steps: [...t.steps, { stage: e.stage, message: e.message }] }));
          break;
        case 'sparql':
          update(key, (t) => ({ ...t, sparql: [...t.sparql, e.query] }));
          break;
        case 'triples':
          update(key, (t) => ({ ...t, triples: { graph_id: e.graph_id, nodes: e.nodes ?? [], edges: e.edges ?? [] } }));
          refreshView(key);
          break;
        case 'answer': {
          gotAnswer = true;
          const { type: _t, ...payload } = e;
          void _t;
          const answer: AnswerPayload = { ...payload, sources: payload.sources ?? [], used_facts: payload.used_facts ?? [] };
          const t = update(key, (t) => ({ ...t, id: e.question_id ?? t.id, answer, learn: e.learn_job ? { state: 'running', job_id: e.learn_job } : t.learn }));
          refreshView(key);
          if (t && graphMatters(t) && latestKey.current === key) app.autoOpenPane(askedAt);
          if (e.learn_job) followLearning(key, e.learn_job, askedAt);
          break;
        }
        case 'error':
          update(key, (t) => ({ ...t, state: 'error', error: e.message }));
          break;
        case 'done':
          update(key, (t) => (t.state === 'running' ? { ...t, state: 'done' } : t));
          break;
      }
    };
    try {
      await api.query(q, onEvent, ac.signal);
      update(key, (t) =>
        t.state === 'running' ? (gotAnswer ? { ...t, state: 'done' } : { ...t, state: 'error', error: 'The stream ended without an answer.' }) : t,
      );
    } catch (err) {
      const aborted = (err as Error).name === 'AbortError';
      update(key, (t) => ({ ...t, state: aborted ? 'cancelled' : 'error', error: aborted ? undefined : String((err as Error).message ?? err) }));
    } finally {
      abortRef.current = null;
      app.refreshEnrichments();
      app.refreshGraph();
      inputRef.current?.focus();
    }
  }

  /** The answer came first; the facts it used from the text are stored by a background job. */
  async function followLearning(key: string, jobId: string, askedAt: number) {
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
      const learn: LearnResult =
        j.status !== 'done'
          ? { state: 'failed', job_id: jobId, note: j.message }
          : {
              state: 'done',
              job_id: jobId,
              graph_id: (r.graph_id as string) ?? null,
              nodes: (r.nodes as GNode[]) ?? [],
              edges: (r.edges as GEdge[]) ?? [],
              created: Number(r.created ?? 0),
              reused: Number(r.reused ?? 0),
              changes: (r.changes as string[]) ?? [],
              note: (r.note as string | undefined) ?? null,
              pending: Boolean(r.pending),
            };
      update(key, (t) => ({ ...t, learn }));
      refreshView(key);
      if ((learn.nodes?.length ?? 0) + (learn.edges?.length ?? 0) > 0 && latestKey.current === key) app.autoOpenPane(askedAt);
      app.refreshGraph();
      app.refreshEnrichments();
      return;
    }
  }

  /** A restored question still running in the backend (answer or learning): poll its saved view. */
  async function followRecord(key: string) {
    for (let i = 0; i < 300; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      const t = current(key);
      if (!t?.id) return;
      let rec: QuestionRecord;
      try {
        rec = await api.question(t.id);
      } catch {
        return;
      }
      const next = fromRecord(rec);
      update(key, () => next);
      refreshView(key);
      if (next.state !== 'pending' && next.learn?.state !== 'running') {
        app.refreshGraph();
        return;
      }
    }
  }

  /** Show this question's one view, with an optional emphasis (a clicked source). Always opens the pane. */
  function showTurn(t: Turn, emphasis: Emphasis | null = null) {
    app.showView(viewOf(t, emphasis), { open: 'user' });
  }

  function openSource(t: Turn, s: Receipt) {
    if (s.statement) {
      const edge = (t.answer?.used_facts ?? []).find((e) => e.statement === s.statement);
      if (edge) {
        showTurn(t, { kind: 'fact', edge, label: s.quote });
        app.select({ type: 'edge', edge });
        return;
      }
    }
    showTurn(t, { kind: 'chunk', chunk: s.chunk, file: s.file, label: s.path || s.file });
    app.select({ type: 'node', iri: s.chunk });
  }

  async function clearAll() {
    if (!window.confirm('Delete the saved chat history? Each question’s saved graph view goes with it. The graph and the facts learned from questions are kept.')) return;
    try {
      await api.clearQuestions();
      commit([]);
      app.clearHighlight();
    } catch (e) {
      app.notify(`Couldn't clear the history: ${(e as Error).message}`, 'error');
    }
  }

  return (
    <div className={`chat${wide ? ' wide' : ''}`}>
      <div className="pane-header">
        <h2>Chat</h2>
        <span className="hint hide-narrow">Each question is answered on its own (no memory of earlier ones).</span>
        <span className="spacer" />
        {turns.length > 0 && (
          <button className="btn small ghost" onClick={clearAll} disabled={running} title="Delete the saved chat history (the graph is kept)">
            Clear
          </button>
        )}
        {app.pane === 'closed' && (
          <button className="btn small" onClick={() => app.setPane('split')} title="Open the graph next to the chat">
            Show graph ▸
          </button>
        )}
      </div>
      <div className="chat-log" ref={logRef} aria-live="polite" aria-label="Conversation">
        {turns.length === 0 && !loadingHistory && (
          <div className="chat-empty">
            <p>
              Ask a question about your files. Each step is shown as it runs. When the answer uses facts from the graph, or the question adds new facts,
              the graph slides in with just those parts highlighted.
            </p>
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
          <TurnView
            key={t.key}
            turn={t}
            active={app.view?.key === t.key && app.pane !== 'closed'}
            onShow={() => showTurn(t)}
            onSource={(s) => openSource(t, s)}
          />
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
    </div>
  );
}

function TurnView({ turn: t, active, onShow, onSource }: { turn: Turn; active: boolean; onShow: () => void; onSource: (s: Receipt) => void }) {
  const a = t.answer;
  const used = a?.used_facts.length ?? 0;
  const added = newFactCount(t);
  const hasView = !!a && (used > 0 || added > 0 || (a.sources?.length ?? 0) > 0);
  return (
    <div className={`turn${active ? ' active' : ''}`}>
      <div className="q-bubble">{t.question}</div>
      {t.steps.length > 0 && (
        <details open={t.state === 'running' || (!a && !t.restored)}>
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
      {t.state === 'pending' && <div className="hint">Still being answered by the backend…</div>}
      {a && (
        <div className={`answer ${a.status}`}>
          <div className="answer-head">
            <span className={`badge ${a.status}`}>{STATUS_LABEL[a.status] ?? a.status}</span>
            {a.created_graph && (
              <span className="badge new" title={a.created_graph}>
                + {shortGraph(a.created_graph)}
              </span>
            )}
            <span className="spacer" />
            {hasView && (
              <button className="btn small ghost" onClick={onShow} title="Open the graph with this question's view">
                Show in graph
              </button>
            )}
          </div>
          <div className="answer-text">{a.text}</div>
          {a.status === 'no_data' && a.reason && <div className="hint">Why: {a.reason}</div>}
          <GraphUse turn={t} used={used} added={added} />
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
                  <li key={i} className={`source${s.statement ? ' fact' : ''}`}>
                    <button className="source-btn" onClick={() => onSource(s)} title={s.statement ? 'Show this fact in the graph' : 'Show this passage in the graph'}>
                      <div className="quote">“{s.quote}”</div>
                      <div className="where">
                        <span className="kind">{s.statement ? 'Graph fact' : 'Passage'}</span> · {s.path || (s.file?.startsWith('http') ? tail(s.file) : s.file) || '(unknown file)'} ·{' '}
                        <span className="mono">{tail(s.chunk)}</span>
                        {s.status && s.status !== 'live' && (
                          <>
                            {' '}
                            <span className={`badge ${s.status}`}>{s.status === 'pending' ? 'pending review' : s.status}</span>
                          </>
                        )}
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {t.sparql.length > 0 && (
        <details
          onToggle={(e) => {
            if ((e.currentTarget as HTMLDetailsElement).open && a) onShow();
          }}
        >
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

/** Says which kind of graph highlight applies to this answer. */
function GraphUse({ turn: t, used, added }: { turn: Turn; used: number; added: number }) {
  const a = t.answer!;
  const parts: JSX.Element[] = [];
  if (used > 0)
    parts.push(
      <span key="u" className="use-tag used">
        Answer used {plural(used, 'graph fact')}
      </span>,
    );
  if (added > 0)
    parts.push(
      <span key="n" className="use-tag new">
        This question added {plural(added, 'new fact')}
      </span>,
    );
  if (!parts.length && t.learn?.state === 'running') parts.push(<span key="l" className="hint">Learning new facts in the background…</span>);
  if (!parts.length && a.sources.length > 0 && (a.status === 'answered' || a.status === 'partial'))
    parts.push(
      <span key="t" className="hint">
        Answered from text passages only
      </span>,
    );
  if (!parts.length) return null;
  return <div className="graph-use">{parts}</div>;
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

function LearnStatus({ learn }: { learn: LearnResult }) {
  if (learn.state === 'running') return null; // GraphUse says it
  if (learn.state === 'failed') return <div className="hint">Storing facts failed{learn.note ? `: ${learn.note}` : ''}.</div>;
  if (learn.state === 'interrupted') return <div className="hint">Learning did not finish{learn.note ? ` (${learn.note})` : ''}.</div>;
  const changes = learn.changes ?? [];
  if (!learn.created && !changes.length) return <div className="hint">Nothing new to store{learn.note ? ` (${learn.note})` : ''}.</div>;
  return (
    <details className="learned">
      <summary>
        Learned {learn.created ?? 0} new fact{learn.created === 1 ? '' : 's'}
        {learn.reused ? `, more evidence for ${learn.reused}` : ''}
        {learn.pending ? ' (waiting for review)' : ''}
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

