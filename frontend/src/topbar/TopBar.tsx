import { useEffect, useRef, useState } from 'react';
import { api, MOCK, type Settings } from '../api';
import { useApp } from '../store';
import { PurgeModal } from './PurgeModal';
import { SparqlModal } from './SparqlModal';
import { SyncModal } from './SyncModal';

export type ThemePref = 'system' | 'light' | 'dark';

const findKey = (s: Settings | null, name: string) => (s ? Object.keys(s).find((k) => k.toLowerCase() === name) : undefined);

const FEATURED: { name: string; label: string; desc: string }[] = [
  { name: 'similarity_threshold', label: 'Similarity threshold', desc: 'Min cosine for links between chunks in different files' },
  { name: 'same_file_links', label: 'Same-file links', desc: 'Also link similar chunks within one file' },
  { name: 'same_file_threshold', label: 'Same-file threshold', desc: 'Min cosine for same-file links' },
];
const SECRET = /key|secret|token|password/i;

export function TopBar({ theme, setTheme }: { theme: ThemePref; setTheme: (t: ThemePref) => void }) {
  const app = useApp();
  const [modal, setModal] = useState<'sync' | 'sparql' | 'purge' | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

  // Health, polled.
  useEffect(() => {
    let alive = true;
    const tick = () =>
      api
        .health()
        .then((h) => alive && app.setHealth(h))
        .catch((e) => alive && app.setHealth(null, String(e.message ?? e)));
    tick();
    const t = window.setInterval(tick, 15000);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    api
      .getSettings()
      .then(app.setSettings)
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [app.health?.ok]);

  // Pending review items, so the queue is reachable while the graph pane is closed.
  const [pending, setPending] = useState(0);
  useEffect(() => {
    api
      .reviewQueue()
      .then((q) => setPending(q.length))
      .catch(() => setPending(0));
  }, [app.enrichVersion, app.graphVersion]);

  const aaKey = findKey(app.settings, 'auto_accept') ?? 'auto_accept';
  const autoAccept = app.settings ? app.settings[aaKey] !== false : true;

  async function patch(p: Partial<Settings>) {
    try {
      app.setSettings(await api.patchSettings(p));
    } catch (e) {
      app.notify(`Couldn't save setting: ${(e as Error).message}`, 'error');
    }
  }

  const h = app.health;
  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark" aria-hidden />
        Knowledge Graph
      </div>
      <span
        className="health"
        role="status"
        title={app.healthError ? `Backend unreachable: ${app.healthError}` : h ? `Model: ${h.model || '—'}${h.offline ? ' (offline mode)' : ''}` : 'Checking backend…'}
      >
        <span className={`dot ${app.healthError ? 'bad' : h ? (h.ok ? (h.offline ? 'warn' : 'ok') : 'bad') : ''}`} />
        {app.healthError ? 'Backend offline' : h ? (h.offline ? 'Offline mode' : h.model || 'Online') : 'Checking…'}
        {h?.offline && h.model && <span className="hint hide-narrow">· {h.model}</span>}
        {MOCK && <span className="badge pending">mock</span>}
      </span>
      <span className="hint hide-narrow" title="Connected sources">
        Source: local folder
      </span>
      <span className="spacer" />
      <label className="toggle" title="On: new facts, entities and terms are accepted after the automatic checks (still highlighted, can be rejected later). Off: they wait in the review queue and stay out of other answers.">
        <input type="checkbox" checked={autoAccept} disabled={!app.settings} onChange={(e) => patch({ [aaKey]: e.target.checked })} />
        Auto-accept
      </label>
      {pending > 0 && (
        <button
          className="btn"
          onClick={() => {
            if (app.pane === 'closed') app.setPane('split');
            app.openInspector('review');
          }}
          title="New facts waiting for your review"
        >
          Review ({pending})
        </button>
      )}
      <button className="btn primary" onClick={() => setModal('sync')}>
        Sync
      </button>
      <button className="btn" onClick={() => setModal('sparql')}>
        SPARQL
      </button>
      <button className="btn" onClick={() => setModal('purge')}>
        Purge hidden…
      </button>
      <div className="popover-wrap">
        <button className="btn" aria-expanded={settingsOpen} aria-haspopup="dialog" onClick={() => setSettingsOpen((v) => !v)}>
          Settings
        </button>
        {settingsOpen && <SettingsPopover onClose={() => setSettingsOpen(false)} patch={patch} />}
      </div>
      <button
        className="btn ghost icon-btn"
        onClick={() => setTheme(theme === 'system' ? 'light' : theme === 'light' ? 'dark' : 'system')}
        aria-label={`Theme: ${theme}. Click to change.`}
        title={`Theme: ${theme}`}
      >
        {theme === 'dark' ? '☾' : theme === 'light' ? '☀' : '◐'}
      </button>
      {modal === 'sync' && <SyncModal onClose={() => setModal(null)} />}
      {modal === 'sparql' && <SparqlModal onClose={() => setModal(null)} />}
      {modal === 'purge' && <PurgeModal onClose={() => setModal(null)} />}
    </header>
  );
}

function SettingsPopover({ onClose, patch }: { onClose: () => void; patch: (p: Partial<Settings>) => Promise<void> }) {
  const app = useApp();
  const ref = useRef<HTMLDivElement>(null);
  const s = app.settings;

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.parentElement!.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    ref.current?.querySelector<HTMLElement>('input')?.focus();
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  if (!s)
    return (
      <div className="popover" ref={ref} role="dialog" aria-label="Settings">
        <div className="hint">Settings unavailable (backend not reachable).</div>
      </div>
    );

  const featuredKeys = FEATURED.map((f) => ({ ...f, key: findKey(s, f.name) })).filter((f) => f.key) as (typeof FEATURED[number] & { key: string })[];
  const used = new Set([...featuredKeys.map((f) => f.key), findKey(s, 'auto_accept')]);
  const rest = Object.keys(s).filter((k) => !used.has(k) && !SECRET.test(k));

  return (
    <div className="popover" ref={ref} role="dialog" aria-label="Settings">
      <p className="sec-label" style={{ margin: 0 }}>
        Similarity
      </p>
      {featuredKeys.map((f) => (
        <SettingRow key={f.key} k={f.key} label={f.label} desc={f.desc} value={s[f.key]} patch={patch} />
      ))}
      {featuredKeys.length === 0 && <div className="hint">The backend exposes no similarity settings.</div>}
      {rest.length > 0 && (
        <details>
          <summary>More settings</summary>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 8 }}>
            {rest.map((k) => (
              <SettingRow key={k} k={k} label={k} value={s[k]} patch={patch} />
            ))}
          </div>
        </details>
      )}
      <div className="hint">Changes apply to the next Sync or query.</div>
    </div>
  );
}

function SettingRow({
  k,
  label,
  desc,
  value,
  patch,
}: {
  k: string;
  label: string;
  desc?: string;
  value: unknown;
  patch: (p: Partial<Settings>) => Promise<void>;
}) {
  const [draft, setDraft] = useState(String(value ?? ''));
  useEffect(() => setDraft(String(value ?? '')), [value]);
  const id = `set-${k}`;
  const commit = () => {
    if (typeof value === 'number') {
      const n = Number(draft);
      if (!Number.isNaN(n) && n !== value) patch({ [k]: n });
      else setDraft(String(value));
    } else if (draft !== String(value ?? '')) patch({ [k]: draft });
  };
  return (
    <div className="setting-row">
      <label htmlFor={id}>
        <div>{label}</div>
        {desc && <div className="desc">{desc}</div>}
      </label>
      {typeof value === 'boolean' ? (
        <input id={id} type="checkbox" checked={value} onChange={(e) => patch({ [k]: e.target.checked })} style={{ justifySelf: 'end' }} />
      ) : typeof value === 'number' ? (
        <input
          id={id}
          type="number"
          step={value % 1 === 0 && value > 1 ? 1 : 0.01}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => e.key === 'Enter' && commit()}
        />
      ) : (
        <input id={id} type="text" value={draft} onChange={(e) => setDraft(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === 'Enter' && commit()} />
      )}
    </div>
  );
}
