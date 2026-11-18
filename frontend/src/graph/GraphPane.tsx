import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import cytoscape, { type Core, type ElementDefinition, type NodeSingular } from 'cytoscape';
import fcose from 'cytoscape-fcose';
import { api, VIEW_LAYERS, type GEdge, type GNode, type GraphData, type ViewLayer } from '../api';
import { guessKind, tail } from '../api/iri';
import { edgeKey, useApp } from '../store';
import { buildStyle, ENTITY_CLASSES, entityColor, kindColor } from './style';
import { buildView, type ViewEdge } from './view';

cytoscape.use(fcose);

const LAYER_LABEL: Record<ViewLayer, string> = {
  structure: 'Structure',
  mentions: 'Mentions',
  similarity: 'Similarity',
  enrichment: 'Enrichments',
};
const ALL_LAYERS = new Set<ViewLayer>(VIEW_LAYERS);
const MAX_EXPAND = 150;
const isHasChunk = (p: string) => /[#/]hasChunk$/.test(p);
const liveish = (s: string) => s === 'live' || s === 'pending';

/** One "expand on click": a node and its first neighbours (both directions). Back undoes the last one. */
interface Expansion {
  iri: string;
  label: string;
  nodes: GNode[];
  edges: GEdge[];
}

const placeholder = (id: string, e?: GEdge): GNode => ({
  id,
  label: tail(id),
  kind: guessKind(id),
  layer: (e?.layer as GNode['layer']) ?? 'enrichment',
  status: 'live',
  graph: e?.graph ?? '',
});

export function GraphPane({ theme }: { theme: string }) {
  const app = useApp();
  const { layers, showStale, includeQuestions, view, graphVersion, selection } = app;
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const viewEdges = useRef(new Map<string, ViewEdge>());
  const [base, setBase] = useState<GraphData>({ nodes: [], edges: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [wholeGraph, setWholeGraph] = useState(false);
  const [expansions, setExpansions] = useState<Expansion[]>([]);
  const [fetched, setFetched] = useState<Map<string, GNode>>(() => new Map());
  const [showClasses, setShowClasses] = useState(false);
  const [expandOnClick, setExpandOnClick] = useState(true);
  const [legendOpen, setLegendOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [laying, setLaying] = useState(false);

  // A different question (or Sync) starts from its own highlighted view.
  useEffect(() => setExpansions([]), [view?.key]);

  // ---------------------------------------------------------- data
  // Structure is always requested so chunks can be rolled up to their files (whole graph) and cited
  // chunks can be drawn with their file (highlighted view).
  const fetchLayers = useMemo(() => {
    if (!wholeGraph) return VIEW_LAYERS;
    const l = new Set<ViewLayer>(layers);
    l.add('structure');
    return VIEW_LAYERS.filter((x) => l.has(x));
  }, [layers, wholeGraph]);
  const staleQ = wholeGraph && showStale;
  const questionsQ = wholeGraph && includeQuestions;

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const g = await api.graph({ include_stale: staleQ, include_questions: questionsQ, layers: fetchLayers });
      setBase({ nodes: g.nodes ?? [], edges: g.edges ?? [] });
    } catch (e) {
      setError(String((e as Error).message ?? e));
    } finally {
      setLoading(false);
    }
  }, [staleQ, questionsQ, fetchLayers]);

  useEffect(() => {
    load();
  }, [load, graphVersion]);

  /** Every node we know, for labels and kinds (the backend's copy wins for fresh status). */
  const index = useMemo(() => {
    const m = new Map<string, GNode>(fetched);
    for (const x of expansions) for (const n of x.nodes) m.set(n.id, n);
    for (const n of view?.added.nodes ?? []) m.set(n.id, n);
    for (const n of base.nodes) m.set(n.id, n);
    return m;
  }, [base, view, expansions, fetched]);
  const indexRef = useRef(index);
  indexRef.current = index;

  const hasChunkOf = useMemo(() => {
    const m = new Map<string, GEdge>();
    for (const e of base.edges) if (isHasChunk(e.predicate)) m.set(e.target, e);
    return m;
  }, [base]);

  /** The question's highlighted elements (+ expansions): what the default view draws. */
  const hl = useMemo(() => {
    const nodes = new Map<string, GNode>();
    const edges = new Map<string, GEdge>();
    const want = new Set<string>();
    const cited = new Set<string>(); // chunk and file nodes of cited passages
    const citedEdges = new Set<string>();
    const whyNodes = new Set<string>(); // chunk/file nodes a "not in your files" reason is based on
    const whyEdges = new Set<string>();
    const addEdge = (e: GEdge) => {
      edges.set(e.id, e);
      want.add(e.source);
      want.add(e.target);
    };
    if (view) {
      for (const n of view.added.nodes) nodes.set(n.id, n);
      for (const e of view.used) addEdge(e);
      for (const e of view.added.edges) addEdge(e);
      const chunks = view.chunks.map((c) => c.chunk);
      if (view.emphasis?.kind === 'chunk') chunks.push(view.emphasis.chunk);
      if (view.emphasis?.kind === 'fact') addEdge(view.emphasis.edge);
      for (const f of view.why?.facts ?? []) {
        addEdge(f);
        whyEdges.add(f.id);
        whyNodes.add(f.source);
        whyNodes.add(f.target);
      }
      for (const w of view.why?.chunks ?? []) {
        want.add(w.chunk);
        whyNodes.add(w.chunk);
        const he = hasChunkOf.get(w.chunk);
        if (he) {
          addEdge(he);
          whyNodes.add(he.source);
          whyEdges.add(he.id);
        }
      }
      for (const c of chunks) {
        want.add(c);
        cited.add(c);
        const he = hasChunkOf.get(c);
        if (he) {
          addEdge(he);
          cited.add(he.source);
          citedEdges.add(he.id);
        }
      }
    }
    for (const x of expansions) {
      for (const n of x.nodes) if (!nodes.has(n.id)) nodes.set(n.id, n);
      for (const e of x.edges) addEdge(e);
    }
    const missing: string[] = [];
    for (const id of want) {
      if (nodes.has(id)) continue;
      const n = index.get(id);
      if (!n) missing.push(id);
      nodes.set(id, n ?? placeholder(id));
    }
    return { nodes, edges, cited, citedEdges, whyNodes, whyEdges, missing };
  }, [view, expansions, index, hasChunkOf]);

  // Labels for endpoints the loaded graph does not contain (e.g. value nodes, hidden items).
  useEffect(() => {
    const todo = hl.missing.filter((id) => !fetched.has(id)).slice(0, 40);
    if (!todo.length || loading) return;
    let alive = true;
    Promise.all(
      todo.map((id) =>
        api
          .node(id)
          .then((d): GNode => ({ id, label: d.label || tail(id), kind: d.kind ?? guessKind(id), type: d.types?.[0] ? tail(d.types[0]) : undefined, layer: 'enrichment', status: d.status ?? 'live', graph: '' }))
          .catch((): GNode => placeholder(id)),
      ),
    ).then((ns) => {
      if (!alive) return;
      setFetched((prev) => {
        const m = new Map(prev);
        for (const n of ns) m.set(n.id, n);
        return m;
      });
    });
    return () => {
      alive = false;
    };
  }, [hl.missing, fetched, loading]);

  const drawn = useMemo(() => {
    const forcedNodes = new Set(hl.nodes.keys());
    const forcedEdges = new Set(hl.edges.keys());
    if (!wholeGraph) {
      return buildView(hl.nodes, hl.edges, { layers: ALL_LAYERS, showStale: true, includeQuestions: false, showClasses: false, forcedNodes, forcedEdges });
    }
    const allNodes = new Map(hl.nodes);
    for (const n of base.nodes) allNodes.set(n.id, n);
    const allEdges = new Map(hl.edges);
    for (const e of base.edges) allEdges.set(e.id, e);
    return buildView(allNodes, allEdges, { layers, showStale, includeQuestions, showClasses, forcedNodes, forcedEdges });
  }, [hl, base, wholeGraph, layers, showStale, includeQuestions, showClasses]);

  // ---------------------------------------------------------- expansion
  const expansionsRef = useRef(expansions);
  expansionsRef.current = expansions;
  const expand = useCallback(
    async (iri: string, opts?: { quiet?: boolean }) => {
      if (expansionsRef.current.some((x) => x.iri === iri)) return;
      try {
        const d = await api.node(iri);
        const edges = [...(d.outgoing ?? []), ...(d.incoming ?? [])]
          .filter((e) => staleQ || liveish(String(e.status)))
          .filter((e) => e.layer !== 'questions' || questionsQ)
          .map((e) => ({ ...e, id: e.id || edgeKey(e) }));
        const limited = edges.slice(0, MAX_EXPAND);
        if (edges.length > MAX_EXPAND && !opts?.quiet) app.notify(`Showing ${MAX_EXPAND} of ${edges.length} neighbours of ${d.label}.`);
        const known = indexRef.current;
        const nodes = new Map<string, GNode>();
        nodes.set(
          d.iri,
          known.get(d.iri) ?? { id: d.iri, label: d.label || tail(d.iri), kind: d.kind ?? guessKind(d.iri), type: d.types?.[0] ? tail(d.types[0]) : undefined, layer: 'enrichment', status: d.status ?? 'live', graph: '' },
        );
        for (const e of limited) for (const end of [e.source, e.target]) if (!nodes.has(end)) nodes.set(end, known.get(end) ?? placeholder(end, e));
        setExpansions((prev) => (prev.some((x) => x.iri === iri) ? prev : [...prev, { iri, label: d.label || tail(iri), nodes: [...nodes.values()], edges: limited }]));
      } catch (e) {
        if (!opts?.quiet) app.notify(`Couldn't expand: ${(e as Error).message}`, 'error');
      }
    },
    [app, staleQ, questionsQ],
  );
  const expandRef = useRef(expand);
  expandRef.current = expand;
  const expandOnClickRef = useRef(expandOnClick);
  expandOnClickRef.current = expandOnClick;
  const selectRef = useRef(app.select);
  selectRef.current = app.select;

  // ---------------------------------------------------------- cytoscape init
  useEffect(() => {
    const cy = cytoscape({
      container: containerRef.current!,
      style: buildStyle(),
      wheelSensitivity: 0.25,
      minZoom: 0.05,
      maxZoom: 4,
      boxSelectionEnabled: false,
      selectionType: 'single',
    });
    cyRef.current = cy;
    cy.on('tap', 'node', (evt) => {
      const id = evt.target.id();
      selectRef.current({ type: 'node', iri: id });
      if (expandOnClickRef.current) expandRef.current(id, { quiet: true });
    });
    cy.on('tap', 'edge', (evt) => {
      const ve = viewEdges.current.get(evt.target.id());
      if (ve) selectRef.current({ type: 'edge', edge: ve.members[0], members: ve.members });
    });
    const ro = new ResizeObserver(() => cy.resize());
    ro.observe(containerRef.current!);
    return () => {
      ro.disconnect();
      cy.destroy();
      cyRef.current = null;
    };
  }, []);

  useEffect(() => {
    cyRef.current?.style(buildStyle());
  }, [theme]);

  // ---------------------------------------------------------- centring on what matters
  /** Fit the emphasised elements, else the highlights, else everything. */
  const wholeGraphRef = useRef(wholeGraph);
  wholeGraphRef.current = wholeGraph;
  const centre = useCallback(() => {
    const cy = cyRef.current;
    if (!cy || cy.elements().empty()) return;
    let eles = cy.$('.emph');
    if (eles.empty()) eles = wholeGraphRef.current ? cy.$('.new, .used, .used-end') : cy.elements();
    if (eles.empty()) eles = cy.elements();
    const area = eles.closedNeighborhood();
    const box = area.boundingBox();
    const zoom = Math.min(1.5, cy.width() / (box.w + 160), cy.height() / (box.h + 160));
    cy.animate({ zoom, center: { eles: area } }, { duration: 400 });
  }, []);
  const pendingCentre = useRef(false);

  // ---------------------------------------------------------- layout
  const runLayout = useCallback(
    (mode: 'full' | 'incremental', newIds: string[] = [], keepPositions = false) => {
      const cy = cyRef.current;
      if (!cy || cy.nodes().length === 0) return;
      const n = cy.nodes().length;
      const commonOpts = {
        name: 'fcose',
        animate: n < 600,
        animationDuration: 450,
        nodeRepulsion: () => 5500,
        idealEdgeLength: () => (n < 12 ? 130 : n < 60 ? 90 : 60),
        nodeSeparation: 60,
        packComponents: true,
        padding: 30,
      };
      if (mode === 'full') {
        setLaying(true);
        const l = cy.layout({
          ...commonOpts,
          quality: n > 900 ? 'draft' : 'default',
          randomize: !keepPositions,
          fit: true,
          numIter: n > 1500 ? 800 : 2500,
        } as cytoscape.LayoutOptions);
        l.one('layoutstop', () => {
          setLaying(false);
          if (pendingCentre.current) {
            pendingCentre.current = false;
            centre();
          }
        });
        setTimeout(() => {
          // the pane may have closed (and its graph been destroyed) in the meantime
          if (cyRef.current !== cy || cy.destroyed()) return setLaying(false);
          l.run();
        }, n > 900 ? 30 : 0);
        return;
      }
      const fresh = cy.collection(newIds.map((id) => cy.getElementById(id)).filter((e) => e.nonempty()));
      if (fresh.empty()) return;
      const hood = fresh.closedNeighborhood().nodes();
      const fixed = hood.difference(fresh).map((x: NodeSingular) => ({ nodeId: x.id(), position: { ...x.position() } }));
      hood
        .layout({
          ...commonOpts,
          quality: 'default',
          randomize: false,
          fit: false,
          animate: true,
          fixedNodeConstraint: fixed.length ? fixed : undefined,
          numIter: 1200,
        } as cytoscape.LayoutOptions)
        .run();
    },
    [centre],
  );

  // ---------------------------------------------------------- sync drawn view → cytoscape
  const layoutKey = wholeGraph ? 'whole' : `hl:${view?.key ?? ''}`;
  const lastLayoutKey = useRef<string | null>(null);
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    viewEdges.current = new Map(drawn.edges.map((e) => [e.id, e]));
    const want = new Set<string>();
    for (const n of drawn.nodes) want.add(n.id);
    for (const e of drawn.edges) want.add(e.id);

    const added: string[] = [];
    let removed = 0;
    cy.batch(() => {
      cy.elements().forEach((el) => {
        if (!want.has(el.id())) {
          el.remove();
          removed++;
        }
      });
      const neighbour = new Map<string, string>();
      for (const e of drawn.edges) {
        neighbour.set(e.source, e.target);
        neighbour.set(e.target, e.source);
      }
      const ext = cy.extent();
      const newDefs: ElementDefinition[] = [];
      for (const n of drawn.nodes) {
        const data = { id: n.id, label: n.label || tail(n.id), kind: n.kind, type: n.type ?? '', status: String(n.status), layer: n.layer, graph: n.graph };
        const el = cy.getElementById(n.id);
        if (el.nonempty()) {
          el.data(data);
        } else {
          const nb = neighbour.get(n.id);
          const nbEl = nb ? cy.getElementById(nb) : null;
          const p =
            nbEl && nbEl.nonempty()
              ? { x: nbEl.position('x') + (Math.random() - 0.5) * 80, y: nbEl.position('y') + (Math.random() - 0.5) * 80 }
              : { x: ext.x1 + Math.random() * ext.w, y: ext.y1 + Math.random() * ext.h };
          newDefs.push({ group: 'nodes', data, position: p });
          added.push(n.id);
        }
      }
      cy.add(newDefs);
      const edgeDefs: ElementDefinition[] = [];
      for (const e of drawn.edges) {
        const data = {
          id: e.id,
          source: e.source,
          target: e.target,
          label: e.label,
          predicate: e.predicate,
          layer: e.layer,
          status: e.status,
          score: e.score ?? 0.75,
          count: e.count,
          isType: e.isType,
        };
        const el = cy.getElementById(e.id);
        if (el.nonempty()) el.data(data);
        else edgeDefs.push({ group: 'edges', data });
      }
      cy.add(edgeDefs);
    });

    const total = drawn.nodes.length;
    const keyChanged = lastLayoutKey.current !== layoutKey;
    if (total > 0 && (keyChanged || added.length > Math.max(25, total * 0.3) || removed > total * 0.5)) {
      lastLayoutKey.current = layoutKey;
      runLayout('full');
    } else if (added.length > 0 && !wholeGraph && total < 150) {
      // small highlighted view: re-run the whole layout from the current positions (no overlaps)
      runLayout('full', [], true);
    } else if (added.length > 0) {
      runLayout('incremental', added);
    }
    applyHighlightRef.current();
  }, [drawn, runLayout, layoutKey, wholeGraph]);

  // ---------------------------------------------------------- highlight classes
  const pulseTimer = useRef<number>();
  const highlight = app.highlight;
  const applyHighlight = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.batch(() => {
      cy.elements().removeClass('new used used-end cited why emph pulse');
      if (!view || !highlight) return;
      const emph = view.emphasis;
      cy.nodes().forEach((n) => {
        if (highlight.newNodes.has(n.id())) n.addClass('new');
        if (hl.cited.has(n.id())) n.addClass('used-end');
        if (hl.whyNodes.has(n.id())) n.addClass('why');
        if (emph?.kind === 'chunk') {
          if (n.id() === emph.chunk || n.id() === hasChunkOf.get(emph.chunk)?.source) n.addClass('emph');
        }
      });
      cy.edges().forEach((e) => {
        const ve = viewEdges.current.get(e.id());
        const members = ve?.members ?? [];
        const hit = (s: Set<string>) => s.has(e.id()) || members.some((m) => s.has(m.id) || s.has(edgeKey(m)));
        if (hit(highlight.newEdges)) e.addClass('new');
        if (hit(highlight.used)) {
          e.addClass('used');
          e.source().addClass('used-end');
          e.target().addClass('used-end');
        }
        if (hl.citedEdges.has(e.id()) || members.some((m) => hl.citedEdges.has(m.id))) e.addClass('cited');
        if (hl.whyEdges.has(e.id()) || members.some((m) => hl.whyEdges.has(m.id) || hl.whyEdges.has(edgeKey(m)))) e.addClass('why');
        if (emph?.kind === 'fact') {
          const k = edgeKey(emph.edge);
          if (e.id() === emph.edge.id || members.some((m) => m.id === emph.edge.id || edgeKey(m) === k)) {
            e.addClass('emph');
            e.source().addClass('emph');
            e.target().addClass('emph');
          }
        }
      });
    });
  }, [view, highlight, hl, hasChunkOf]);
  const applyHighlightRef = useRef(applyHighlight);
  applyHighlightRef.current = applyHighlight;

  useEffect(() => {
    applyHighlight();
  }, [applyHighlight]);

  // A view was (re)shown: pulse what is new, then centre on the emphasis / highlights.
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy || !view) return;
    window.clearInterval(pulseTimer.current);
    let i = 0;
    pulseTimer.current = window.setInterval(() => {
      cy.$('.new').toggleClass('pulse', i % 2 === 0);
      if (++i >= 6) {
        window.clearInterval(pulseTimer.current);
        cy.$('.pulse').removeClass('pulse');
      }
    }, 420);
    pendingCentre.current = true;
    const t = setTimeout(() => {
      if (pendingCentre.current) {
        pendingCentre.current = false;
        centre();
      }
    }, 700);
    return () => {
      clearTimeout(t);
      window.clearInterval(pulseTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view?.at]);

  // Switching between the highlighted view and the whole graph re-centres on the highlights after the layout.
  useEffect(() => {
    pendingCentre.current = true;
  }, [wholeGraph]);

  // ---------------------------------------------------------- selection sync
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.elements(':selected').unselect();
    if (selection?.type === 'node') cy.getElementById(selection.iri).select();
    if (selection?.type === 'edge') {
      const k = edgeKey(selection.edge);
      const id = [...viewEdges.current.values()].find((v) => v.members.some((m) => m.id === selection.edge.id || edgeKey(m) === k))?.id;
      if (id) cy.getElementById(id).select();
    }
  }, [selection, drawn]);

  // Focus requests (inspector links, SPARQL cells): add the node (and its neighbours) if it is not drawn.
  const pendingFocus = useRef<string | null>(null);
  useEffect(() => {
    const req = app.focusRequest;
    if (!req) return;
    app.select({ type: 'node', iri: req.iri });
    const cy = cyRef.current;
    if (cy?.getElementById(req.iri).nonempty()) {
      cy.animate({ center: { eles: cy.getElementById(req.iri) }, zoom: Math.max(cy.zoom(), 1.2) }, { duration: 350 });
    } else {
      pendingFocus.current = req.iri;
      expand(req.iri, { quiet: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [app.focusRequest]);
  useEffect(() => {
    const id = pendingFocus.current;
    const cy = cyRef.current;
    if (id && cy?.getElementById(id).nonempty()) {
      pendingFocus.current = null;
      cy.getElementById(id).select();
      setTimeout(() => cy.animate({ center: { eles: cy.getElementById(id) }, zoom: Math.max(cy.zoom(), 1.2) }, { duration: 350 }), 400);
    }
  }, [drawn]);

  // ---------------------------------------------------------- toolbar actions
  const zoomBy = (f: number) => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.animate({ zoom: { level: cy.zoom() * f, position: { x: cy.width() / 2, y: cy.height() / 2 } as never }, duration: 150 } as never);
  };
  const fit = () => cyRef.current?.animate({ fit: { eles: cyRef.current.elements(), padding: 30 } }, { duration: 300 });
  const doSearch = () => {
    const q = search.trim().toLowerCase();
    const cy = cyRef.current;
    if (!q || !cy) return;
    const match = (label: string, id: string) => label.toLowerCase().includes(q) || id.toLowerCase().endsWith(q);
    const hit = cy.nodes().filter((n) => match(String(n.data('label')), n.id()));
    if (hit.nonempty()) {
      const first = hit[0];
      app.select({ type: 'node', iri: first.id() });
      cy.animate({ fit: { eles: hit.length > 1 ? hit : first.closedNeighborhood(), padding: 80 } }, { duration: 350 });
      return;
    }
    // Not drawn: find it in the graph and add it (with its neighbours) to the view.
    const found = [...index.values()].find((n) => match(n.label || '', n.id));
    if (!found) {
      app.notify(`No node matches “${search}”.`);
      return;
    }
    app.select({ type: 'node', iri: found.id });
    pendingFocus.current = found.id;
    expand(found.id);
  };

  const emptyHighlighted = !wholeGraph && drawn.nodes.length === 0;
  const usedCount = view?.used.length ?? 0;
  const passageCount = view?.chunks.length ?? 0;
  const whyPassages = view?.why?.chunks.length ?? 0;
  const whyFacts = view?.why?.facts.length ?? 0;
  const whyCount = whyPassages + whyFacts;
  const newEdges = view?.added.edges.length ?? 0;
  const newNodes = view?.added.nodes.length ?? 0;
  const last = expansions[expansions.length - 1];

  return (
    <>
      <div className="graph-toolbar" role="toolbar" aria-label="Graph controls">
        <label className="toggle" title="Off: only what this question used or added. On: the whole graph with the highlights on top.">
          <input type="checkbox" checked={wholeGraph} onChange={(e) => setWholeGraph(e.target.checked)} />
          Show whole graph
        </label>
        {wholeGraph && (
          <>
            <span className="sep" />
            <div className="group" role="group" aria-label="Layers">
              <span className="sec-label" style={{ margin: 0 }}>
                Layers
              </span>
              {VIEW_LAYERS.map((l) => (
                <button key={l} className="chip" aria-pressed={layers.has(l)} onClick={() => app.toggleLayer(l)}>
                  {LAYER_LABEL[l]}
                </button>
              ))}
              <button className="chip" aria-pressed={showClasses} onClick={() => setShowClasses((v) => !v)} title="Show class nodes and rdf:type links">
                Classes
              </button>
            </div>
            <span className="sep" />
            <label className="toggle" title="Viewer only: reveal stale, superseded, removed, orphaned and rejected items, greyed out. Chat never reads them.">
              <input type="checkbox" checked={showStale} onChange={(e) => app.setShowStale(e.target.checked)} />
              Show stale
            </label>
            <label className="toggle" title="Viewer only: show question nodes. Chat never reads the questions graph.">
              <input type="checkbox" checked={includeQuestions} onChange={(e) => app.setIncludeQuestions(e.target.checked)} />
              Include questions
            </label>
          </>
        )}
        <span className="sep" />
        <label className="toggle" title="Clicking a node also adds its first neighbours (both directions)">
          <input type="checkbox" checked={expandOnClick} onChange={(e) => setExpandOnClick(e.target.checked)} />
          Expand on click
        </label>
        <button
          className="btn small"
          onClick={() => setExpansions((x) => x.slice(0, -1))}
          disabled={!last}
          title={last ? `Undo the last expansion (${last.label})` : 'Nothing expanded'}
        >
          ← Back{expansions.length > 1 ? ` (${expansions.length})` : ''}
        </button>
        {expansions.length > 1 && (
          <button className="btn small ghost" onClick={() => setExpansions([])} title="Remove all expansions">
            Reset
          </button>
        )}
        <span className="spacer" />
        <form
          className="group"
          onSubmit={(e) => {
            e.preventDefault();
            doSearch();
          }}
        >
          <label htmlFor="graph-search" className="sr-only">
            Find node
          </label>
          <input id="graph-search" type="search" placeholder="Find node…" value={search} onChange={(e) => setSearch(e.target.value)} style={{ width: 140 }} />
        </form>
      </div>
      {view && (usedCount + passageCount > 0 || newEdges + newNodes > 0 || whyCount > 0 || view.emphasis) && (
        <div className="view-strip" role="status" aria-label="Highlight legend">
          {view.kind === 'question' && usedCount + passageCount > 0 && (
            <span className="key used" title="Existing facts and links the answer came from, and the passages it cited">
              <i aria-hidden />
              Used for this answer: {usedCount > 0 && `${usedCount} fact${usedCount === 1 ? '' : 's'}`}
              {usedCount > 0 && passageCount > 0 && ', '}
              {passageCount > 0 && `${passageCount} passage${passageCount === 1 ? '' : 's'}`}
            </span>
          )}
          {newEdges + newNodes > 0 && (
            <span className="key new" title="Added to the graph by this question's learning step (or this Sync)">
              <i aria-hidden />
              {view.addedLabel}: {newEdges > 0 && `${newEdges} fact${newEdges === 1 ? '' : 's'}/link${newEdges === 1 ? '' : 's'}`}
              {newEdges > 0 && newNodes > 0 && ', '}
              {newNodes > 0 && `${newNodes} node${newNodes === 1 ? '' : 's'}`}
            </span>
          )}
          {whyCount > 0 && (
            <span className="key why" title="The passages and facts that were checked and found not to answer the question: what the 'Why' is based on">
              <i aria-hidden />
              Basis of the “why”: {whyPassages > 0 && `${whyPassages} passage${whyPassages === 1 ? '' : 's'}`}
              {whyPassages > 0 && whyFacts > 0 && ', '}
              {whyFacts > 0 && `${whyFacts} fact${whyFacts === 1 ? '' : 's'}`}
            </span>
          )}
          {view.emphasis && (
            <span className="key emph" title={view.emphasis.label ?? ''}>
              <i aria-hidden />
              {view.emphasis.kind === 'chunk' ? 'Passage' : 'Fact'}: {view.emphasis.label ? shorten(view.emphasis.label, 60) : view.emphasis.kind}
              <button className="btn small ghost" onClick={() => app.setEmphasis(null)} aria-label="Clear the emphasis">
                ✕
              </button>
            </span>
          )}
        </div>
      )}
      <div className="graph-wrap">
        <div className="cy" ref={containerRef} aria-label="Knowledge graph" role="img" />
        {legendOpen && <Legend />}
        <div className="graph-overlay tr">
          <button className="btn icon-btn" onClick={() => zoomBy(1.3)} aria-label="Zoom in" title="Zoom in">
            +
          </button>
          <button className="btn icon-btn" onClick={() => zoomBy(1 / 1.3)} aria-label="Zoom out" title="Zoom out">
            −
          </button>
          <button className="btn icon-btn" onClick={fit} aria-label="Fit to screen" title="Fit to screen">
            ⤢
          </button>
          <button className="btn icon-btn" onClick={() => runLayout('full')} aria-label="Re-run layout" title="Re-run layout">
            ↻
          </button>
          <button className="btn icon-btn" onClick={() => setLegendOpen((v) => !v)} aria-pressed={legendOpen} aria-label="Legend" title="Legend">
            ?
          </button>
        </div>
        <div className="graph-overlay bl">
          <div className="graph-status">
            {wholeGraph ? 'Whole graph' : 'Highlighted only'} · {drawn.nodes.length} nodes · {drawn.edges.length} edges
            {expansions.length > 0 && ` · ${expansions.length} expanded`}
            {wholeGraph && drawn.hiddenChunks > 0 && ` · ${drawn.hiddenChunks} chunks rolled up into files (turn on Structure to see them)`}
            {laying && ' · laying out…'}
          </div>
        </div>
        {loading && drawn.nodes.length === 0 && !emptyHighlighted && <div className="center-msg">Loading graph…</div>}
        {error && (
          <div className="center-msg error" style={{ pointerEvents: 'auto', flexDirection: 'column', gap: 8 }}>
            <div>Couldn't load the graph: {error}</div>
            <button className="btn" onClick={load}>
              Retry
            </button>
          </div>
        )}
        {!error && emptyHighlighted && (
          <div className="center-msg" style={{ pointerEvents: 'auto', flexDirection: 'column', gap: 10 }}>
            <div>
              {!view
                ? 'Ask a question, or click a source under an answer, to see the facts behind it here.'
                : view.kind === 'question'
                  ? 'Nothing from the graph was used or added for this question (yet).'
                  : 'Nothing was added.'}
            </div>
            <button className="btn small" onClick={() => setWholeGraph(true)}>
              Show whole graph
            </button>
          </div>
        )}
        {!loading && !error && wholeGraph && drawn.nodes.length === 0 && (
          <div className="center-msg">Nothing to show. Turn on a layer, or run Sync to ingest your files.</div>
        )}
      </div>
    </>
  );
}

const shorten = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

function Legend() {
  const kinds: [string, string, string][] = [
    ['Folder', kindColor('folder'), '4px'],
    ['File', kindColor('file'), '1px'],
    ['Chunk', kindColor('chunk'), '50%'],
    ['Class', kindColor('class'), '1px'],
    ['Question', kindColor('question'), '50%'],
  ];
  return (
    <div className="legend" aria-label="Legend">
      {kinds.map(([l, c, r]) => (
        <div className="row" key={l}>
          <span className="sw" style={{ background: c, borderRadius: r }} />
          {l}
        </div>
      ))}
      {ENTITY_CLASSES.map((c) => (
        <div className="row" key={c}>
          <span className="sw" style={{ background: entityColor(c) }} />
          {c}
        </div>
      ))}
      <div className="row">
        <span className="sw" style={{ background: entityColor() }} />
        Other entity
      </div>
      <div className="row">
        <span className="sw" style={{ border: '2px dashed var(--muted)', background: 'var(--g-hidden)' }} />
        Hidden (stale…)
      </div>
      <div className="row">
        <span className="sw" style={{ border: '2px dashed var(--accent)' }} />
        Pending review
      </div>
      <div className="row">
        <span className="sw" style={{ border: '3px solid var(--accent)' }} />
        New from this question
      </div>
      <div className="row">
        <span className="sw" style={{ border: '3px double var(--used)' }} />
        Used for this answer
      </div>
      <div className="row">
        <span className="sw" style={{ border: '3px dotted var(--why)' }} />
        Basis of a “why” (not in your files)
      </div>
      <div className="row">
        <span className="sw" style={{ border: '3px solid var(--primary)', boxShadow: '0 0 0 3px var(--emph-soft)' }} />
        Clicked source
      </div>
    </div>
  );
}
