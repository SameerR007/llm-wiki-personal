import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, MOCK, type Settings } from '../api';
import { useApp } from '../store';
import { IconCode, IconFolder, IconGear, IconGraph, IconLogo, IconMoon, IconMore, IconAuto, IconSun, IconSync, IconTrash } from '../components/icons';
import { middlePath } from '../format';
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
  const [menu, setMenu] = useState<'settings' | 'more' | null>(null);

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

  // The knowledge folder: from /api/health; an older backend has it in settings and no file count there.
  const h = app.health;
  const [filesFallback, setFilesFallback] = useState<number | null>(null);
  const needFallback = !!h && h.file_count === undefined;
  useEffect(() => {
    if (!needFallback) return;
    api
      .files()
      .then((fs) => setFilesFallback(fs.filter((f) => f.status === 'live').length))
      .catch(() => setFilesFallback(null));
  }, [needFallback, app.graphVersion]);
  const kbDir = h?.kb_dir ?? (typeof app.settings?.kb_dir === 'string' ? (app.settings.kb_dir as string) : null);
  useEffect(() => {
    app.setKb({ dir: kbDir, fileCount: h?.file_count ?? filesFallback, lastSyncAt: h?.last_sync_at ?? null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kbDir, h?.file_count, h?.last_sync_at, filesFallback]);

  // How much of the folder path fits next to the actions.
  const [winW, setWinW] = useState(() => window.innerWidth);
  useEffect(() => {
    const f = () => setWinW(window.innerWidth);
    window.addEventListener('resize', f);
    return () => window.removeEventListener('resize', f);
  }, []);
  const pathBudget = winW >= 1300 ? 80 : winW >= 1100 ? 60 : winW >= 900 ? 44 : 32;

  // The empty chat screen can ask for the Sync dialog.
  useEffect(() => {
    if (app.syncRequest > 0) setModal('sync');
  }, [app.syncRequest]);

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

  const state = app.healthError ? 'bad' : h ? (h.ok ? (h.offline ? 'warn' : 'ok') : 'bad') : 'idle';
  const statusText = app.healthError ? 'Backend offline' : h ? (h.ok ? (h.offline ? 'Offline mode' : h.model || 'Online') : 'Not configured') : 'Connecting…';
  const statusTitle = app.healthError
    ? `Backend unreachable: ${app.healthError}`
    : h
      ? [`Model: ${h.model || '—'}${h.offline ? ' (offline mode)' : ''}`, ...(h.problems ?? [])].join('\n')
      : 'Checking backend…';

  return (
    <header className="topbar">
      <div className="brand">
        <IconLogo size={24} />
        <span className="brand-name">Knowledge Graph</span>
      </div>
      <span className={`status-pill ${state}`} role="status" title={statusTitle}>
        <span className="dot" />
        <span className="status-text">{statusText}</span>
        {MOCK && <span className="mock-tag">mock</span>}
      </span>
      {kbDir && (
        <span className="source-path hide-xs" title={`Knowledge folder: ${kbDir}`}>
          <IconFolder size={15} />
          <span className="path-text">{middlePath(kbDir, pathBudget)}</span>
        </span>
      )}
      <span className="spacer" />
      <div className="topbar-actions">
        {pending > 0 && (
          <button
            className="btn review-btn"
            onClick={() => {
              if (app.pane === 'closed') app.setPane('split');
              app.openInspector('review');
            }}
            title="New facts waiting for your review"
          >
            Review <span className="count">{pending}</span>
          </button>
        )}
        <label
          className="switch"
          title="On: new facts, entities and terms are accepted after the automatic checks (still highlighted, can be rejected later). Off: they wait in the review queue and stay out of other answers."
        >
          <input type="checkbox" role="switch" checked={autoAccept} disabled={!app.settings} onChange={(e) => patch({ [aaKey]: e.target.checked })} />
          <span className="track" aria-hidden />
          <span className="hide-narrow">Auto-accept</span>
        </label>
        <span className="tb-sep" aria-hidden />
        <button
          className={`btn ghost icon-btn${app.pane !== 'closed' ? ' active' : ''}`}
          onClick={() => app.setPane(app.pane === 'closed' ? 'split' : 'closed')}
          aria-label={app.pane === 'closed' ? 'Open the graph panel' : 'Close the graph panel'}
          aria-pressed={app.pane !== 'closed'}
          title={app.pane === 'closed' ? 'Open the graph panel' : 'Close the graph panel'}
        >
          <IconGraph size={18} />
        </button>
        <div className="popover-wrap">
          <button
            className="btn ghost icon-btn"
            aria-label="Settings"
            title="Settings"
            aria-expanded={menu === 'settings'}
            aria-haspopup="dialog"
            onClick={() => setMenu((m) => (m === 'settings' ? null : 'settings'))}
          >
            <IconGear size={18} />
          </button>
          {menu === 'settings' && <SettingsPopover onClose={() => setMenu(null)} patch={patch} />}
        </div>
        <button
          className="btn ghost icon-btn"
          onClick={() => setTheme(theme === 'system' ? 'light' : theme === 'light' ? 'dark' : 'system')}
          aria-label={`Theme: ${theme}. Click to change.`}
          title={`Theme: ${theme === 'system' ? 'follow the system' : theme}`}
        >
          {theme === 'dark' ? <IconMoon size={18} /> : theme === 'light' ? <IconSun size={18} /> : <IconAuto size={18} />}
        </button>
        <div className="popover-wrap">
          <button
            className="btn ghost icon-btn"
            aria-label="More tools"
            title="More tools"
            aria-expanded={menu === 'more'}
            aria-haspopup="menu"
            onClick={() => setMenu((m) => (m === 'more' ? null : 'more'))}
          >
            <IconMore size={18} />
          </button>
          {menu === 'more' && (
            <Menu onClose={() => setMenu(null)}>
              <button role="menuitem" onClick={() => (setMenu(null), setModal('sparql'))}>
                <IconCode size={16} />
                <span>
                  SPARQL console
                  <small>Read-only queries over the graph</small>
                </span>
              </button>
              <button role="menuitem" onClick={() => (setMenu(null), setModal('purge'))}>
                <IconTrash size={16} />
                <span>
                  Purge hidden items…
                  <small>Remove stale and rejected items, with a backup</small>
                </span>
              </button>
            </Menu>
          )}
        </div>
        <button className="btn primary sync-btn" onClick={() => setModal('sync')} title="Scan the knowledge folder and index what changed">
          <IconSync size={16} />
          Sync
        </button>
      </div>
      {modal === 'sync' && <SyncModal onClose={() => setModal(null)} />}
      {modal === 'sparql' && <SparqlModal onClose={() => setModal(null)} />}
      {modal === 'purge' && <PurgeModal onClose={() => setModal(null)} />}
    </header>
  );
}

/** A small dropdown menu that closes on outside click and Escape. */
function Menu({ onClose, children }: { onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.parentElement!.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    ref.current?.querySelector<HTMLElement>('button')?.focus();
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);
  return (
    <div className="popover menu" role="menu" ref={ref}>
      {children}
    </div>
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
  const rest = Object.keys(s).filter((k) => !used.has(k) && !SECRET.test(k) && k !== 'kb_dir');

  return (
    <div className="popover" ref={ref} role="dialog" aria-label="Settings">
      <div className="popover-title">Settings</div>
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
