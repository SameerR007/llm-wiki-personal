import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api, type AnswerPayload, type AnswerStatus, type GEdge, type GNode, type LearnResult, type QueryEvent, type QuestionRecord, type Receipt } from '../api';
import { tail } from '../api/iri';
import { IconArrow, IconBroom, IconChevron, IconFile, IconFolder, IconGraph, IconLogo, IconNode, IconSend, IconStop, IconSync } from '../components/icons';
import { middlePath, splitPath, timeAgo } from '../format';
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
    why: t.answer?.status === 'no_data' ? t.answer?.why_evidence : undefined,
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

  // Auto-grow the composer between 1 and 6 lines.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const max = parseFloat(getComputedStyle(el).lineHeight || '24') * 6 + 4;
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
    el.style.overflowY = el.scrollHeight > max ? 'auto' : 'hidden';
  }, [input]);

  const empty = turns.length === 0 && !loadingHistory;

  return (
    <div className={`chat${wide ? ' wide' : ''}`}>
      <div className="chat-scroll" ref={logRef}>
        {(turns.length > 0 || app.pane === 'closed') && (
          <div className="chat-toolbar">
            <span className="spacer" />
            {app.pane === 'closed' && (
              <button className="btn small ghost" onClick={() => app.setPane('split')} title="Open the graph next to the chat">
                <IconGraph size={15} /> Show graph
              </button>
            )}
            {turns.length > 0 && (
              <button className="btn small ghost" onClick={clearAll} disabled={running} title="Delete the saved chat history (the graph is kept)">
                <IconBroom size={15} /> Clear chat
              </button>
            )}
          </div>
        )}
        <div className="chat-column" aria-live="polite" aria-label="Conversation">
          {empty && <EmptyState onAsk={ask} />}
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
      </div>
      <div className="composer-dock">
        <form
          className={`composer${running ? ' busy' : ''}`}
          onSubmit={(e) => {
            e.preventDefault();
            ask(input);
          }}
          onClick={(e) => {
            if (e.target === e.currentTarget) inputRef.current?.focus();
          }}
        >
          <label htmlFor="chat-q" className="sr-only">
            Question
          </label>
          <textarea
            id="chat-q"
            ref={inputRef}
            rows={1}
            placeholder={running ? 'Working on your question…' : 'Ask anything about your files…'}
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
            <button type="button" className="send-btn stop" onClick={() => abortRef.current?.abort()} aria-label="Stop" title="Stop">
              <IconStop size={18} />
            </button>
          ) : (
            <button type="submit" className="send-btn" disabled={!input.trim()} aria-label="Send" title="Send (Enter)">
              <IconSend size={18} />
            </button>
          )}
        </form>
        <div className="composer-hint">
          <span>
            <kbd>Enter</kbd> to send · <kbd>Shift</kbd>+<kbd>Enter</kbd> for a new line
          </span>
          <span className="hide-narrow">Each question is answered on its own, from your files only.</span>
        </div>
      </div>
    </div>
  );
}

/** The welcome screen: what this does, which folder it answers from, and starters from that folder. */
function EmptyState({ onAsk }: { onAsk: (q: string) => void }) {
  const app = useApp();
  const { dir, fileCount, lastSyncAt } = app.kb;
  const [sugg, setSugg] = useState<string[] | null>(null);
  const hasFiles = (fileCount ?? 0) > 0;
  useEffect(() => {
    let alive = true;
    if (fileCount === 0) {
      setSugg([]);
      return;
    }
    api
      .suggestions()
      .then((s) => alive && setSugg(s.questions ?? []))
      .catch(() => alive && setSugg([])); // older backend without /api/suggestions: no starters
    return () => {
      alive = false;
    };
  }, [fileCount, lastSyncAt, app.graphVersion]);
  const synced = timeAgo(lastSyncAt);
  return (
    <div className="welcome">
      <div className="welcome-mark">
        <IconLogo size={44} />
      </div>
      <h1 className="welcome-title">{hasFiles || fileCount === null ? 'What would you like to know?' : 'Your knowledge graph is empty'}</h1>
      <p className="welcome-lede">
        Ask in plain language. Answers come from your own files, with the quotes they are based on, and say so when your files don't contain the answer.
      </p>
      {dir && (
        <div className="kb-card" title={dir}>
          <span className="kb-icon">
            <IconFolder size={20} />
          </span>
          <span className="kb-text">
            <span className="kb-label">Answering from</span>
            <span className="kb-path">{middlePath(dir, 56)}</span>
          </span>
          <span className="kb-meta">
            {fileCount != null && <span>{fileCount === 1 ? '1 file' : `${fileCount} files`}</span>}
            {synced && <span>synced {synced}</span>}
          </span>
        </div>
      )}
      {fileCount === 0 ? (
        <div className="welcome-sync">
          <p>
            Press <strong>Sync</strong> to index <span className="mono-inline">{dir ?? 'your knowledge folder'}</span>. You'll see what will be read before anything runs.
          </p>
          <button className="btn primary" onClick={app.requestSync}>
            <IconSync size={16} /> Sync now
          </button>
        </div>
      ) : sugg === null ? (
        <div className="suggestions loading" aria-hidden>
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="suggestion skeleton" />
          ))}
        </div>
      ) : sugg.length > 0 ? (
        <>
          <p className="welcome-sub">Suggested from your files</p>
          <div className="suggestions">
            {sugg.map((q) => (
              <button key={q} className="suggestion" onClick={() => onAsk(q)}>
                <span>{q}</span>
                <IconArrow size={16} />
              </button>
            ))}
          </div>
        </>
      ) : null}
    </div>
  );
}

function Steps({ turn: t }: { turn: Turn }) {
  const live = t.state === 'running';
  const last = t.steps[t.steps.length - 1];
  return (
    <details className="steps-box">
      <summary>
        {live ? (
          <>
            <span className="spinner" aria-hidden />
            <span className="steps-live">{last ? last.message : 'Starting…'}</span>
          </>
        ) : (
          <>
            <IconChevron size={14} className="chev" />
            {plural(t.steps.length, 'step')}
            {t.triples && ` · ${t.triples.nodes.length} new nodes, ${t.triples.edges.length} new edges`}
          </>
        )}
      </summary>
      <ol className="steps">
        {t.steps.map((s, i) => (
          <li key={i} className={live && i === t.steps.length - 1 ? 'current' : ''}>
            <span className="stage">{s.stage}</span>
            <span>{s.message}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function SourceCard({ s, onClick }: { s: Receipt; onClick: () => void }) {
  const path = s.path || (s.file?.startsWith('http') ? tail(s.file) : s.file) || '(unknown file)';
  const { dir, name } = splitPath(path);
  const fact = !!s.statement;
  return (
    <li>
      <button className={`source-card${fact ? ' fact' : ''}`} onClick={onClick} title={`${fact ? 'Show this fact in the graph' : 'Show this passage in the graph'}\n${path}`}>
        <span className="src-head">
          <span className="src-icon">{fact ? <IconNode size={14} /> : <IconFile size={14} />}</span>
          <span className="src-path">
            {dir && <span className="src-dir">{dir}</span>}
            <span className="src-name">{name}</span>
          </span>
          {s.status && s.status !== 'live' && <span className={`badge ${s.status}`}>{s.status === 'pending' ? 'pending review' : s.status}</span>}
        </span>
        <span className="src-quote">{s.quote}</span>
        <span className="src-kind">{fact ? 'Graph fact' : 'Passage'}</span>
      </button>
    </li>
  );
}

function TurnView({ turn: t, active, onShow, onSource }: { turn: Turn; active: boolean; onShow: () => void; onSource: (s: Receipt) => void }) {
  const a = t.answer;
  const used = a?.used_facts.length ?? 0;
  const added = newFactCount(t);
  const whyCount = (a?.why_evidence?.chunks.length ?? 0) + (a?.why_evidence?.facts.length ?? 0);
  const hasView = !!a && (used > 0 || added > 0 || (a.sources?.length ?? 0) > 0 || (a.status === 'no_data' && whyCount > 0));
  const timing = a?.timings?.total != null ? a.timings : null;
  return (
    <article className={`turn${active ? ' active' : ''}`}>
      <div className="q-row">
        <div className="q-bubble">{t.question}</div>
      </div>
      {(t.steps.length > 0 || t.state === 'running') && !a && <Steps turn={t} />}
      {t.state === 'pending' && (
        <div className="working">
          <span className="spinner" aria-hidden /> Still being answered by the backend…
        </div>
      )}
      {a && (
        <div className={`answer ${a.status}`}>
          <div className="answer-head">
            <span className={`status ${a.status}`}>
              <span className="status-dot" aria-hidden />
              {STATUS_LABEL[a.status] ?? a.status}
            </span>
            <GraphUse turn={t} used={used} added={added} />
            <span className="spacer" />
            {hasView && (
              <button className="btn small ghost show-graph" onClick={onShow} title="Open the graph with this question's view">
                <IconGraph size={15} /> Show in graph
              </button>
            )}
          </div>
          <div className="answer-text">{a.text}</div>
          {a.status === 'no_data' && a.reason && <div className="answer-note">Why: {a.reason}</div>}
          {a.status === 'partial' && a.missing && <div className="answer-note partial">Not stated in your files: {a.missing}</div>}
          {a.rows && a.rows.length > 0 && <RowsTable rows={a.rows} />}
          {a.sources.length > 0 && (
            <div className="sources-wrap">
              <div className="sec-label">
                Sources <span className="count">{a.sources.length}</span>
              </div>
              <ul className="sources">
                {a.sources.map((s, i) => (
                  <SourceCard key={i} s={s} onClick={() => onSource(s)} />
                ))}
              </ul>
            </div>
          )}
          <div className="answer-foot">
            {t.steps.length > 0 && <Steps turn={t} />}
            {t.sparql.length > 0 && (
              <details
                className="sparql-box"
                onToggle={(e) => {
                  if ((e.currentTarget as HTMLDetailsElement).open && a) onShow();
                }}
              >
                <summary>
                  <IconChevron size={14} className="chev" />
                  SPARQL ({t.sparql.length})
                </summary>
                {t.sparql.map((q, i) => (
                  <pre className="code" key={i}>
                    {q}
                  </pre>
                ))}
              </details>
            )}
            {t.learn && <LearnStatus learn={t.learn} />}
            <span className="spacer" />
            {timing && (
              <span className="meta" title={Object.entries(timing).map(([k, v]) => `${k}: ${v}s`).join(', ')}>
                {timing.total}s
                {timing.graph != null && ` · graph ${timing.graph}s · text ${timing.text}s · answer ${timing.compose ?? 0}s`}
              </span>
            )}
          </div>
        </div>
      )}
      {!a && t.sparql.length > 0 && (
        <details className="sparql-box">
          <summary>
            <IconChevron size={14} className="chev" />
            SPARQL ({t.sparql.length})
          </summary>
          {t.sparql.map((q, i) => (
            <pre className="code" key={i}>
              {q}
            </pre>
          ))}
        </details>
      )}
      {t.state === 'error' && (
        <div className="answer error">
          <div className="answer-head">
            <span className="status failed">
              <span className="status-dot" aria-hidden />
              Error
            </span>
          </div>
          <div className="err">{t.error}</div>
        </div>
      )}
      {t.state === 'cancelled' && <div className="working muted">Stopped.</div>}
    </article>
  );
}

/** Says which kind of graph highlight applies to this answer. */
function GraphUse({ turn: t, used, added }: { turn: Turn; used: number; added: number }) {
  const a = t.answer!;
  const parts: JSX.Element[] = [];
  if (used > 0)
    parts.push(
      <span key="u" className="use-tag used" title="Highlighted in blue in the graph">
        Used {plural(used, 'graph fact')}
      </span>,
    );
  if (added > 0)
    parts.push(
      <span key="n" className="use-tag new" title="Highlighted in orange in the graph">
        Added {plural(added, 'new fact')}
      </span>,
    );
  if (!parts.length && t.learn?.state === 'running')
    parts.push(
      <span key="l" className="use-tag muted">
        <span className="spinner small" aria-hidden /> Learning new facts…
      </span>,
    );
  if (!parts.length && a.sources.length > 0 && (a.status === 'answered' || a.status === 'partial'))
    parts.push(
      <span key="t" className="use-tag muted">
        From text passages only
      </span>,
    );
  if (!parts.length) return null;
  return <span className="graph-use">{parts}</span>;
}

function RowsTable({ rows }: { rows: Record<string, unknown>[] }) {
  const vars = Array.from(new Set(rows.flatMap((r) => Object.keys(r))));
  return (
    <details className="rows-box">
      <summary>
        <IconChevron size={14} className="chev" />
        Result rows ({rows.length})
      </summary>
      <div className="table-wrap" style={{ maxHeight: 220, marginTop: 8 }}>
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
  if (learn.state === 'failed') return <span className="meta">Storing facts failed{learn.note ? `: ${learn.note}` : ''}.</span>;
  if (learn.state === 'interrupted') return <span className="meta">Learning did not finish{learn.note ? ` (${learn.note})` : ''}.</span>;
  const changes = learn.changes ?? [];
  if (!learn.created && !changes.length) return <span className="meta">Nothing new to store{learn.note ? ` (${learn.note})` : ''}</span>;
  return (
    <details className="learned">
      <summary>
        <IconChevron size={14} className="chev" />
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
