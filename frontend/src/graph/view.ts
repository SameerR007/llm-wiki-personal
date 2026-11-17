import type { GEdge, GNode, ViewLayer } from '../api';
import { edgeKey } from '../store';

export const RDF_TYPE = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type';

export interface ViewOpts {
  layers: Set<ViewLayer>;
  showStale: boolean;
  includeQuestions: boolean;
  showClasses: boolean;
  /** Node/edge ids that must be shown if their status allows (query/sync additions, expansions). */
  forcedNodes: Set<string>;
  forcedEdges: Set<string>;
}

export interface ViewEdge {
  id: string;
  source: string;
  target: string;
  label: string;
  predicate: string;
  layer: string;
  status: string;
  score?: number;
  count: number;
  isType: boolean;
  /** Original edges behind this drawn edge (several when chunk edges are rolled up to files). */
  members: GEdge[];
}

export interface View {
  nodes: GNode[];
  edges: ViewEdge[];
  hiddenChunks: number;
}

const isLiveish = (s: string) => s === 'live' || s === 'pending';
const isHasChunk = (p: string) => /[#/]hasChunk$/.test(p);

/**
 * Turn raw nodes/edges into what the viewer draws.
 * With the structure layer off, folders and chunks are hidden and edges that touch a
 * chunk are re-attached to the chunk's file (rolled up, with a count), so the mentions
 * and similarity layers stay readable at a few thousand elements.
 */
export function buildView(allNodes: Map<string, GNode>, allEdges: Map<string, GEdge>, o: ViewOpts): View {
  const structureOn = o.layers.has('structure');
  const statusOk = (s: string) => o.showStale || isLiveish(s);

  const chunkFile = new Map<string, string>();
  for (const e of allEdges.values()) if (isHasChunk(e.predicate)) chunkFile.set(e.target, e.source);

  const kindVisible = (n: GNode) => {
    switch (n.kind) {
      case 'folder':
      case 'chunk':
        return structureOn || o.forcedNodes.has(n.id);
      case 'question':
        return o.includeQuestions;
      case 'class':
        return o.showClasses || o.forcedNodes.has(n.id);
      default:
        return true;
    }
  };
  const nodeOk = (n: GNode | undefined): n is GNode => !!n && statusOk(String(n.status)) && kindVisible(n);

  let hiddenChunks = 0;
  for (const n of allNodes.values()) if (n.kind === 'chunk' && !kindVisible(n) && statusOk(String(n.status))) hiddenChunks++;

  const agg = new Map<string, ViewEdge>();
  const endpoints = new Set<string>();

  const resolve = (id: string): string | null => {
    const n = allNodes.get(id);
    if (!n) return null;
    if (n.kind === 'chunk' && !kindVisible(n)) {
      const f = chunkFile.get(id);
      const fn = f ? allNodes.get(f) : undefined;
      return nodeOk(fn) ? fn.id : null;
    }
    return nodeOk(n) ? n.id : null;
  };

  for (const e of allEdges.values()) {
    if (!statusOk(String(e.status))) continue;
    const forced = o.forcedEdges.has(e.id) || o.forcedEdges.has(edgeKey(e));
    const isType = e.predicate === RDF_TYPE;
    if (isType && !o.showClasses && !forced) continue;
    if (e.layer === 'questions') {
      if (!o.includeQuestions) continue;
    } else if (!forced) {
      if (!o.layers.has(e.layer as ViewLayer)) continue;
    }
    const s = resolve(e.source);
    const t = resolve(e.target);
    if (!s || !t || s === t) continue;
    const rerouted = s !== e.source || t !== e.target;
    const key = rerouted ? `agg:${s}|${e.predicate}|${t}` : e.id;
    const prev = agg.get(key);
    if (prev) {
      prev.count++;
      prev.members.push(e);
      if (e.score !== undefined) prev.score = Math.max(prev.score ?? 0, e.score);
      if (isLiveish(String(e.status))) prev.status = e.status === 'live' || prev.status === 'live' ? 'live' : 'pending';
    } else {
      agg.set(key, {
        id: key,
        source: s,
        target: t,
        label: e.label || e.predicate,
        predicate: e.predicate,
        layer: e.layer,
        status: String(e.status),
        score: e.score,
        count: 1,
        isType,
        members: [e],
      });
    }
    endpoints.add(s);
    endpoints.add(t);
  }

  const nodes: GNode[] = [];
  for (const n of allNodes.values()) {
    if (!nodeOk(n)) continue;
    const layerOn =
      n.kind === 'file' ||
      (n.layer === 'questions' ? o.includeQuestions : o.layers.has(n.layer as ViewLayer)) ||
      (n.kind === 'class' && o.showClasses);
    if (layerOn || endpoints.has(n.id) || o.forcedNodes.has(n.id)) nodes.push(n);
  }
  const ids = new Set(nodes.map((n) => n.id));
  const edges = [...agg.values()].filter((e) => ids.has(e.source) && ids.has(e.target));
  for (const e of edges) if (e.count > 1) e.label = `${e.label} ×${e.count}`;
  return { nodes, edges, hiddenChunks };
}
