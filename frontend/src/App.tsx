import { useEffect, useRef, useState } from 'react';
import { ChatPane } from './chat/ChatPane';
import { GraphPane } from './graph/GraphPane';
import { Inspector } from './inspector/Inspector';
import { AppProvider, useApp } from './store';
import { TopBar, type ThemePref } from './topbar/TopBar';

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
  const [left, setLeft] = useState(() => load('kg.left', 360));
  const [right, setRight] = useState(() => load('kg.right', 360));
  useEffect(() => save('kg.theme', theme), [theme]);
  useEffect(() => save('kg.left', left), [left]);
  useEffect(() => save('kg.right', right), [right]);
  const clamp = (v: number) => Math.max(240, Math.min(window.innerWidth * 0.45, v));

  return (
    <div className="app">
      <TopBar theme={theme} setTheme={setTheme} />
      <div className="panes">
        <section className="pane" style={{ width: left, flex: 'none' }} aria-label="Chat">
          <ChatPane />
        </section>
        <Resizer label="Resize chat pane" onDelta={(dx) => setLeft((w) => clamp(w + dx))} />
        <section className="pane center" aria-label="Graph">
          <GraphPane theme={resolved} />
        </section>
        <Resizer label="Resize inspector pane" onDelta={(dx) => setRight((w) => clamp(w - dx))} />
        <section className="pane" style={{ width: right, flex: 'none' }} aria-label="Inspector">
          <Inspector />
        </section>
      </div>
      {app.toast && (
        <div className={`toast${app.toast.kind === 'error' ? ' error' : ''}`} role={app.toast.kind === 'error' ? 'alert' : 'status'}>
          {app.toast.text}
        </div>
      )}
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
