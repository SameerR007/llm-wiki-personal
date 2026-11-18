import { useEffect, useRef, useState } from 'react';
import { ChatPane } from './chat/ChatPane';
import { GraphPane } from './graph/GraphPane';
import { Inspector } from './inspector/Inspector';
import { AppProvider, useApp } from './store';
import { TopBar, type ThemePref } from './topbar/TopBar';
import { IconClose, IconMax, IconPanel, IconSplit } from './components/icons';

const load = <T,>(k: string, d: T): T => {
  try {
    const v = localStorage.getItem(k);
    return v ? (JSON.parse(v) as T) : d;
  } catch {
    return d;
  }
};
const save = (k: string, v: unknown) => {
  try {
    localStorage.setItem(k, JSON.stringify(v));
  } catch {
    /* ignore */
  }
};

function useResolvedTheme(pref: ThemePref): string {
  const [sys, setSys] = useState(() => (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
  useEffect(() => {
    const mq = matchMedia('(prefers-color-scheme: dark)');
    const f = () => setSys(mq.matches ? 'dark' : 'light');
    mq.addEventListener('change', f);
    return () => mq.removeEventListener('change', f);
  }, []);
  useEffect(() => {
    if (pref === 'system') document.documentElement.removeAttribute('data-theme');
    else document.documentElement.setAttribute('data-theme', pref);
  }, [pref]);
  return pref === 'system' ? sys : pref;
}

/** A keyboard- and mouse-draggable separator between panes. */
function Resizer({ onDelta, label }: { onDelta: (dx: number) => void; label: string }) {
  const [drag, setDrag] = useState(false);
  const last = useRef(0);
  return (
    <button
      className={`resizer${drag ? ' dragging' : ''}`}
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      onPointerDown={(e) => {
        (e.target as HTMLElement).setPointerCapture(e.pointerId);
        last.current = e.clientX;
        setDrag(true);
      }}
      onPointerMove={(e) => {
        if (!drag) return;
        onDelta(e.clientX - last.current);
        last.current = e.clientX;
      }}
      onPointerUp={() => setDrag(false)}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') onDelta(-20);
        if (e.key === 'ArrowRight') onDelta(20);
      }}
    />
  );
}

function Shell() {
  const app = useApp();
  const [theme, setTheme] = useState<ThemePref>(() => load('kg.theme', 'system'));
  const resolved = useResolvedTheme(theme);
  // share of the window the chat takes in split mode (the graph pane gets the rest)
  const [ratio, setRatio] = useState(() => load('kg.split', 0.5));
  const [inspW, setInspW] = useState(() => load('kg.inspector', 340));
  const panesRef = useRef<HTMLDivElement>(null);
  useEffect(() => save('kg.theme', theme), [theme]);
  useEffect(() => save('kg.split', ratio), [ratio]);
  useEffect(() => save('kg.inspector', inspW), [inspW]);
  const { pane } = app;

  return (
    <div className="app">
      <TopBar theme={theme} setTheme={setTheme} />
      <div className={`panes mode-${pane}`} ref={panesRef}>
        {pane !== 'max' && (
          <section className="pane chat-pane" style={pane === 'split' ? { flex: `0 0 ${(ratio * 100).toFixed(2)}%` } : { flex: 1 }} aria-label="Chat">
            <ChatPane wide={pane === 'closed'} />
          </section>
        )}
        {pane === 'split' && (
          <Resizer
            label="Resize chat and graph"
            onDelta={(dx) => {
              const w = panesRef.current?.clientWidth || window.innerWidth;
              setRatio((r) => Math.max(0.22, Math.min(0.78, r + dx / w)));
            }}
          />
        )}
        {pane !== 'closed' && (
          <section className="pane center graph-region" aria-label="Graph">
            <GraphHeader />
            <div className="graph-body">
              <div className="graph-body-inner">
              <div className="graph-col">
                <GraphPane theme={resolved} />
              </div>
              {app.inspector.open && (
                <>
                  <Resizer label="Resize details" onDelta={(dx) => setInspW((w: number) => Math.max(240, Math.min(640, w - dx)))} />
                  <div className="insp-col" style={{ width: inspW }}>
                    <Inspector />
                  </div>
                </>
              )}
              </div>
            </div>
          </section>
        )}
      </div>
      {app.toast && (
        <div className={`toast${app.toast.kind === 'error' ? ' error' : ''}`} role={app.toast.kind === 'error' ? 'alert' : 'status'}>
          {app.toast.text}
        </div>
      )}
    </div>
  );
}

/** Title and pane controls of the graph pane: details, split, maximise, close. */
function GraphHeader() {
  const app = useApp();
  const v = app.view;
  return (
    <div className="pane-header graph-header">
      <h2>Graph</h2>
      {v && (
        <span className="view-title" title={v.label}>
          {v.kind === 'question' ? `“${v.label}”` : v.label}
        </span>
      )}
      <span className="spacer" />
      <button
        className="btn small ghost"
        aria-pressed={app.inspector.open}
        onClick={() => (app.inspector.open ? app.closeInspector() : app.openInspector())}
        title="Node details, enrichments timeline and review queue"
      >
        <IconPanel size={15} /> Details
      </button>
      <span className="pane-ctl" role="group" aria-label="Graph pane size">
        <button className="btn small ghost" aria-pressed={app.pane === 'split'} onClick={() => app.setPane('split')} title="Split: chat and graph side by side">
          <IconSplit size={15} /> <span className="hide-narrow">Split</span>
        </button>
        <button className="btn small ghost" aria-pressed={app.pane === 'max'} onClick={() => app.setPane('max')} title="Maximise the graph">
          <IconMax size={15} /> <span className="hide-narrow">Maximise</span>
        </button>
        <button className="btn small ghost icon-btn" onClick={() => app.setPane('closed')} aria-label="Close the graph pane" title="Close the graph (chat fills the window)">
          <IconClose size={15} />
        </button>
      </span>
    </div>
  );
}

export default function App() {
  return (
    <AppProvider>
      <Shell />
    </AppProvider>
  );
}
