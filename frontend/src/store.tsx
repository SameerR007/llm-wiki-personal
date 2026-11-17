import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import type { GEdge, GNode, Health, Settings, ViewLayer } from './api';

export type Selection =
  | { type: 'node'; iri: string }
  | { type: 'edge'; edge: GEdge; members?: GEdge[] }
  | null;

export interface Highlight {
  /** Short description, e.g. "Query: who provides hosting…" or "Sync". */
  label: string;
  newNodes: Set<string>;
  newEdges: Set<string>;
  used: Set<string>; // edge ids and s|p|o keys of facts an answer used
  newEdgeCount: number;
  usedCount: number;
  at: number;
}

export interface Overlay {
  nodes: Map<string, GNode>;
  edges: Map<string, GEdge>;
}

interface Toast {
  text: string;
  kind: 'info' | 'error';
}

export const edgeKey = (e: Pick<GEdge, 'source' | 'predicate' | 'target'>) => `${e.source}|${e.predicate}|${e.target}`;

interface Ctx {
  layers: Set<ViewLayer>;
  toggleLayer(l: ViewLayer): void;
  showStale: boolean;
  setShowStale(v: boolean): void;
  includeQuestions: boolean;
  setIncludeQuestions(v: boolean): void;

  selection: Selection;
  select(s: Selection): void;

  highlight: Highlight | null;
  clearHighlight(): void;
  /** Merge additions (query triples, sync diff) into the viewer and mark them new. */
  showAdditions(label: string, nodes: GNode[], edges: GEdge[], opts?: { append?: boolean }): void;
  /** Mark facts an answer used (merges them into the viewer if absent). */
  showUsed(edges: GEdge[], label?: string): void;
  overlay: Overlay;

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

export function AppProvider({ children }: { children: ReactNode }) {
  const [layers, setLayers] = useState<Set<ViewLayer>>(() => new Set<ViewLayer>(['mentions', 'similarity', 'enrichment']));
  const [showStale, setShowStale] = useState(false);
  const [includeQuestions, setIncludeQuestions] = useState(false);
  const [selection, select] = useState<Selection>(null);
  const [highlight, setHighlight] = useState<Highlight | null>(null);
  const [overlay, setOverlay] = useState<Overlay>(() => ({ nodes: new Map(), edges: new Map() }));
  const [graphVersion, setGV] = useState(0);
  const [enrichVersion, setEV] = useState(0);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [health, setH] = useState<Health | null>(null);
  const [healthError, setHE] = useState<string | null>(null);
  const [focusRequest, setFocus] = useState<{ iri: string; n: number } | null>(null);
  const [toast, setToast] = useState<Toast | null>(null);
  const toastTimer = useRef<number>();

  const toggleLayer = useCallback((l: ViewLayer) => {
    setLayers((prev) => {
      const n = new Set(prev);
      if (n.has(l)) n.delete(l);
      else n.add(l);
      return n;
    });
  }, []);

  const merge = useCallback((nodes: GNode[], edges: GEdge[]) => {
    setOverlay((prev) => {
      const n = new Map(prev.nodes);
      const e = new Map(prev.edges);
      for (const x of nodes) n.set(x.id, x);
      for (const x of edges) e.set(x.id, x);
      return { nodes: n, edges: e };
    });
  }, []);

  const showAdditions = useCallback<Ctx['showAdditions']>(
    (label, nodes, edges, opts) => {
      merge(nodes, edges);
      setHighlight((prev) => {
        const base = opts?.append && prev ? prev : null;
        const nn = new Set(base?.newNodes ?? []);
        const ne = new Set(base?.newEdges ?? []);
        for (const x of nodes) nn.add(x.id);
        for (const x of edges) {
          ne.add(x.id);
          ne.add(edgeKey(x));
        }
        return {
          label,
          newNodes: nn,
          newEdges: ne,
          used: base?.used ?? new Set(),
          newEdgeCount: (base?.newEdgeCount ?? 0) + edges.length,
          usedCount: base?.usedCount ?? 0,
          at: Date.now(),
        };
      });
    },
    [merge],
  );

  const showUsed = useCallback<Ctx['showUsed']>(
    (edges, label) => {
      merge([], edges);
      setHighlight((prev) => {
        const used = new Set<string>();
        for (const x of edges) {
          used.add(x.id);
          used.add(edgeKey(x));
        }
        return {
          label: prev?.label ?? label ?? 'Answer',
          newNodes: prev?.newNodes ?? new Set(),
          newEdges: prev?.newEdges ?? new Set(),
          used,
          newEdgeCount: prev?.newEdgeCount ?? 0,
          usedCount: edges.length,
          at: Date.now(),
        };
      });
    },
    [merge],
  );

  const notify = useCallback((text: string, kind: 'info' | 'error' = 'info') => {
    setToast({ text, kind });
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), kind === 'error' ? 6000 : 3000);
  }, []);

  const value = useMemo<Ctx>(
    () => ({
      layers,
      toggleLayer,
      showStale,
      setShowStale,
      includeQuestions,
      setIncludeQuestions,
      selection,
      select,
      highlight,
      clearHighlight: () => setHighlight(null),
      showAdditions,
      showUsed,
      overlay,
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
      focusNode: (iri) => setFocus((p) => ({ iri, n: (p?.n ?? 0) + 1 })),
      toast,
      notify,
    }),
    [layers, toggleLayer, showStale, includeQuestions, selection, highlight, showAdditions, showUsed, overlay, graphVersion, enrichVersion, settings, health, healthError, focusRequest, toast, notify],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}
