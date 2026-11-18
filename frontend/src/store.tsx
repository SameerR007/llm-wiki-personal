import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import type { GEdge, GNode, Health, Settings, ViewLayer } from './api';

export type Selection =
  | { type: 'node'; iri: string }
  | { type: 'edge'; edge: GEdge; members?: GEdge[] }
  | null;

/** What a click on a source emphasises inside its question's view. */
export type Emphasis =
  | { kind: 'chunk'; chunk: string; file?: string | null; label?: string }
  | { kind: 'fact'; edge: GEdge; label?: string };

/**
 * One graph view: what a question (or a Sync / an enrichment) touched.
 * One question = one view; clicking different sources of it only changes `emphasis`.
 */
export interface GraphView {
  key: string;
  kind: 'question' | 'additions';
  /** Question text, or "Sync" / an enrichment name. */
  label: string;
  /** Existing facts/links the answer came from. */
  used: GEdge[];
  /** Cited text passages (chunk nodes; their file nodes are drawn with them). */
  chunks: { chunk: string; file?: string | null }[];
  /** For a "not in your files" answer: the passages and facts its reason is based on. */
  why?: { chunks: { chunk: string; file?: string | null }[]; facts: GEdge[] };
  /** Nodes/edges this question's learning job (or the Sync / enrichment) added. */
  added: { nodes: GNode[]; edges: GEdge[] };
  /** Legend text for `added`, e.g. "New facts from this question". */
  addedLabel: string;
  emphasis: Emphasis | null;
  /** Bumped on every show, so the viewer re-centres. */
  at: number;
}

/** Ids derived from the active view, for badges and graph classes. */
export interface Highlight {
  label: string;
  newNodes: Set<string>;
  newEdges: Set<string>; // edge ids and s|p|o keys
  used: Set<string>; // edge ids and s|p|o keys of facts an answer used
  newEdgeCount: number;
  usedCount: number;
  at: number;
}

export type PaneMode = 'closed' | 'split' | 'max';
export type InspectorTab = 'details' | 'enrichments' | 'review';

interface Toast {
  text: string;
  kind: 'info' | 'error';
}

export const edgeKey = (e: Pick<GEdge, 'source' | 'predicate' | 'target'>) => `${e.source}|${e.predicate}|${e.target}`;

/** The knowledge folder being answered from (GET /api/health; older backends: settings + files). */
export interface KbInfo {
  dir: string | null;
  fileCount: number | null;
  lastSyncAt: string | null;
}

interface Ctx {
  kb: KbInfo;
  setKb(k: KbInfo): void;
  /** Ask the top bar to open the Sync dialog (e.g. from the empty chat screen). */
  syncRequest: number;
  requestSync(): void;

  layers: Set<ViewLayer>;
  toggleLayer(l: ViewLayer): void;
  showStale: boolean;
  setShowStale(v: boolean): void;
  includeQuestions: boolean;
  setIncludeQuestions(v: boolean): void;

  selection: Selection;
  select(s: Selection): void;

  /** The question (or Sync) whose view the graph pane shows. */
  view: GraphView | null;
  /** Show a view. `open: 'user'` opens the pane (a click); otherwise the pane stays as it is. */
  showView(v: Omit<GraphView, 'at'>, opts?: { open?: 'user' }): void;
  /** Replace the active view's data if it is still `key` (e.g. learning finished); keeps the emphasis. */
  updateView(key: string, v: Omit<GraphView, 'at' | 'emphasis'>): void;
  setEmphasis(e: Emphasis | null): void;
  highlight: Highlight | null;
  clearHighlight(): void;
  /** Show additions (Sync diff, an enrichment graph) as a view and open the pane. */
  showAdditions(label: string, nodes: GNode[], edges: GEdge[]): void;

  pane: PaneMode;
  /** A user's choice of pane mode; it wins over auto-opening for questions asked before it. */
  setPane(m: PaneMode): void;
  /** Auto-open (split) for a question asked at `since`, unless the user changed the pane since then. */
  autoOpenPane(since: number): void;
  inspector: { open: boolean; tab: InspectorTab };
  openInspector(tab?: InspectorTab): void;
  closeInspector(): void;
  setInspectorTab(tab: InspectorTab): void;

  /** Bumped whenever the backend graph may have changed; viewer refetches. */
  graphVersion: number;
  refreshGraph(): void;
  enrichVersion: number;
  refreshEnrichments(): void;

  settings: Settings | null;
  setSettings(s: Settings): void;
  health: Health | null;
  healthError: string | null;
  setHealth(h: Health | null, err?: string | null): void;

  focusRequest: { iri: string; n: number } | null;
  focusNode(iri: string): void;

  toast: Toast | null;
  notify(text: string, kind?: 'info' | 'error'): void;
}

const AppContext = createContext<Ctx | null>(null);

export function useApp(): Ctx {
  const c = useContext(AppContext);
  if (!c) throw new Error('useApp outside provider');
  return c;
}

function highlightOf(v: GraphView | null): Highlight | null {
  if (!v) return null;
  const newNodes = new Set<string>(v.added.nodes.map((n) => n.id));
  const newEdges = new Set<string>();
  for (const e of v.added.edges) {
    newEdges.add(e.id);
    newEdges.add(edgeKey(e));
  }
  const used = new Set<string>();
  for (const e of v.used) {
    used.add(e.id);
    used.add(edgeKey(e));
  }
  return { label: v.label, newNodes, newEdges, used, newEdgeCount: v.added.edges.length, usedCount: v.used.length, at: v.at };
}

export function AppProvider({ children }: { children: ReactNode }) {
  const [layers, setLayers] = useState<Set<ViewLayer>>(() => new Set<ViewLayer>(['mentions', 'similarity', 'enrichment']));
  const [showStale, setShowStale] = useState(false);
  const [includeQuestions, setIncludeQuestions] = useState(false);
  const [selection, setSelection] = useState<Selection>(null);
  const [view, setView] = useState<GraphView | null>(null);
  const [pane, setPaneState] = useState<PaneMode>('closed');
  const lastManualPane = useRef(0);
  const [inspector, setInspector] = useState<{ open: boolean; tab: InspectorTab }>({ open: false, tab: 'details' });
  const [graphVersion, setGV] = useState(0);
  const [enrichVersion, setEV] = useState(0);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [health, setH] = useState<Health | null>(null);
  const [healthError, setHE] = useState<string | null>(null);
  const [focusRequest, setFocus] = useState<{ iri: string; n: number } | null>(null);
  const [toast, setToast] = useState<Toast | null>(null);
  const [kb, setKbState] = useState<KbInfo>({ dir: null, fileCount: null, lastSyncAt: null });
  const [syncRequest, setSyncRequest] = useState(0);
  const setKb = useCallback((k: KbInfo) => {
    setKbState((p) => (p.dir === k.dir && p.fileCount === k.fileCount && p.lastSyncAt === k.lastSyncAt ? p : k));
  }, []);
  const toastTimer = useRef<number>();

  const toggleLayer = useCallback((l: ViewLayer) => {
    setLayers((prev) => {
      const n = new Set(prev);
      if (n.has(l)) n.delete(l);
      else n.add(l);
      return n;
    });
  }, []);

  const setPane = useCallback((m: PaneMode) => {
    lastManualPane.current = Date.now();
    setPaneState(m);
  }, []);
  const openByUser = useCallback(() => {
    lastManualPane.current = Date.now();
    setPaneState((p) => (p === 'closed' ? 'split' : p));
  }, []);
  const autoOpenPane = useCallback((since: number) => {
    if (lastManualPane.current >= since) return;
    setPaneState((p) => (p === 'closed' ? 'split' : p));
  }, []);

  const select = useCallback((s: Selection) => {
    setSelection(s);
    if (s) setInspector({ open: true, tab: 'details' });
  }, []);

  const showView = useCallback<Ctx['showView']>(
    (v, opts) => {
      setView({ ...v, at: Date.now() });
      if (opts?.open === 'user') openByUser();
    },
    [openByUser],
  );
  const updateView = useCallback<Ctx['updateView']>((key, v) => {
    setView((prev) => (prev && prev.key === key ? { ...v, emphasis: prev.emphasis, at: prev.at } : prev));
  }, []);
  const setEmphasis = useCallback((e: Emphasis | null) => setView((prev) => (prev ? { ...prev, emphasis: e, at: Date.now() } : prev)), []);

  const showAdditions = useCallback<Ctx['showAdditions']>(
    (label, nodes, edges) => {
      showView(
        {
          key: `add:${label}:${Date.now()}`,
          kind: 'additions',
          label,
          used: [],
          chunks: [],
          added: { nodes, edges },
          addedLabel: label === 'Sync' ? 'New from this Sync' : 'Added by this enrichment',
          emphasis: null,
        },
        { open: 'user' },
      );
    },
    [showView],
  );

  const notify = useCallback((text: string, kind: 'info' | 'error' = 'info') => {
    setToast({ text, kind });
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), kind === 'error' ? 6000 : 3000);
  }, []);

  const highlight = useMemo(() => highlightOf(view), [view]);

  const value = useMemo<Ctx>(
    () => ({
      kb,
      setKb,
      syncRequest,
      requestSync: () => setSyncRequest((n) => n + 1),
      layers,
      toggleLayer,
      showStale,
      setShowStale,
      includeQuestions,
      setIncludeQuestions,
      selection,
      select,
      view,
      showView,
      updateView,
      setEmphasis,
      highlight,
      clearHighlight: () => setView(null),
      showAdditions,
      pane,
      setPane,
      autoOpenPane,
      inspector,
      openInspector: (tab) => setInspector((p) => ({ open: true, tab: tab ?? p.tab })),
      closeInspector: () => setInspector((p) => ({ ...p, open: false })),
      setInspectorTab: (tab) => setInspector((p) => ({ ...p, tab })),
      graphVersion,
      refreshGraph: () => setGV((v) => v + 1),
      enrichVersion,
      refreshEnrichments: () => setEV((v) => v + 1),
      settings,
      setSettings,
      health,
      healthError,
      setHealth: (h, err = null) => {
        setH(h);
        setHE(err);
      },
      focusRequest,
      focusNode: (iri) => {
        openByUser();
        setFocus((p) => ({ iri, n: (p?.n ?? 0) + 1 }));
      },
      toast,
      notify,
    }),
    [kb, setKb, syncRequest, layers, toggleLayer, showStale, includeQuestions, selection, select, view, showView, updateView, setEmphasis, highlight, showAdditions, pane, setPane, autoOpenPane, inspector, openByUser, graphVersion, enrichVersion, settings, health, healthError, focusRequest, toast, notify],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}
