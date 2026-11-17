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
const MAX_EXPAND = 150;

interface Expanded {
  nodes: Map<string, GNode>;
  edges: Map<string, GEdge>;
}

export function GraphPane({ theme }: { theme: string }) {
  const app = useApp();
  const { layers, showStale, includeQuestions, overlay, highlight, graphVersion, selection } = app;
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<Core | null>(null);
  const viewEdges = useRef(new Map<string, ViewEdge>());
  const firstLayout = useRef(true);
  const [base, setBase] = useState<GraphData>({ nodes: [], edges: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Expanded>(() => ({ nodes: new Map(), edges: new Map() }));
  const [showClasses, setShowClasses] = useState(false);
  const [expandOnClick, setExpandOnClick] = useState(true);
  const [legendOpen, setLegendOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [laying, setLaying] = useState(false);

  // ---------------------------------------------------------- data
  // Structure is always requested so chunks can be rolled up to their files when the
  // structure layer is off; the viewer then hides it client-side.
  const fetchLayers = useMemo(() => {
    const l = new Set<ViewLayer>(layers);
    l.add('structure');
    return VIEW_LAYERS.filter((x) => l.has(x));
  }, [layers]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const g = await api.graph({ include_stale: showStale, include_questions: includeQuestions, layers: fetchLayers });
      setBase({ nodes: g.nodes ?? [], edges: g.edges ?? [] });
    } catch (e) {
      setError(String((e as Error).message ?? e));
    } finally {
      setLoading(false);
    }
  }, [showStale, includeQuestions, fetchLayers]);

  useEffect(() => {
    load();
  }, [load, graphVersion]);

  const allNodes = useMemo(() => {
    const m = new Map<string, GNode>();
    for (const n of overlay.nodes.values()) m.set(n.id, n);
    for (const n of expanded.nodes.values()) m.set(n.id, n);
    for (const n of base.nodes) m.set(n.id, n); // backend wins for fresh status
    return m;
  }, [base, overlay, expanded]);

  const allEdges = useMemo(() => {
    const m = new Map<string, GEdge>();
    for (const e of overlay.edges.values()) m.set(e.id, e);
    for (const e of expanded.edges.values()) m.set(e.id, e);
    for (const e of base.edges) m.set(e.id, e);
    return m;
  }, [base, overlay, expanded]);
  const allNodesRef = useRef(allNodes);
  allNodesRef.current = allNodes;

  const view = useMemo(() => {
    const forcedNodes = new Set<string>([...overlay.nodes.keys(), ...expanded.nodes.keys()]);
    const forcedEdges = new Set<string>([...overlay.edges.keys(), ...expanded.edges.keys()]);
    if (highlight) for (const k of highlight.used) forcedEdges.add(k);
    return buildView(allNodes, allEdges, { layers, showStale, includeQuestions, showClasses, forcedNodes, forcedEdges });
  }, [allNodes, allEdges, layers, showStale, includeQuestions, showClasses, overlay, expanded, highlight]);

  // ---------------------------------------------------------- expansion
  const expand = useCallback(
    async (iri: string, opts?: { quiet?: boolean }) => {
      try {
        const d = await api.node(iri);
        const edges = [...(d.outgoing ?? []), ...(d.incoming ?? [])].filter((e) => showStale || e.status === 'live' || e.status === 'pending');
        const limited = edges.slice(0, MAX_EXPAND);
        if (edges.length > MAX_EXPAND && !opts?.quiet) app.notify(`Showing ${MAX_EXPAND} of ${edges.length} neighbours of ${d.label}.`);
        setExpanded((prev) => {
          const nodes = new Map(prev.nodes);
          const es = new Map(prev.edges);
          const known = allNodesRef.current;
          if (!known.has(d.iri) && !nodes.has(d.iri)) {
            nodes.set(d.iri, {
              id: d.iri,
              label: d.label || tail(d.iri),
              kind: d.kind ?? guessKind(d.iri),
              type: d.types?.[0] ? tail(d.types[0]) : undefined,
              layer: 'enrichment',
              status: d.status ?? 'live',
              graph: '',
            });
          } else if (!nodes.has(d.iri) && known.get(d.iri)) {
            nodes.set(d.iri, known.get(d.iri)!);
          }
          for (const e of limited) {
            es.set(e.id || edgeKey(e), { ...e, id: e.id || edgeKey(e) });
            for (const end of [e.source, e.target]) {
              if (known.has(end)) {
                if (!nodes.has(end)) nodes.set(end, known.get(end)!);
              } else if (!nodes.has(end)) {
                nodes.set(end, { id: end, label: tail(end), kind: guessKind(end), layer: e.layer, status: 'live', graph: e.graph });
              }
            }
          }
          return { nodes, edges: es };
        });
      } catch (e) {
        if (!opts?.quiet) app.notify(`Couldn't expand: ${(e as Error).message}`, 'error');
      }
    },
    [app, showStale],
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

  // ---------------------------------------------------------- layout
  const runLayout = useCallback((mode: 'full' | 'incremental', newIds: string[] = []) => {
    const cy = cyRef.current;
    if (!cy || cy.nodes().length === 0) return;
    const n = cy.nodes().length;
    const commonOpts = {
      name: 'fcose',
      animate: n < 600,
      animationDuration: 450,
      nodeRepulsion: () => 5500,
      idealEdgeLength: () => 60,
      nodeSeparation: 60,
      packComponents: true,
      padding: 30,
    };
    if (mode === 'full') {
      setLaying(true);
      const l = cy.layout({
        ...commonOpts,
        quality: n > 900 ? 'draft' : 'default',
        randomize: true,
        fit: true,
        numIter: n > 1500 ? 800 : 2500,
      } as cytoscape.LayoutOptions);
      l.one('layoutstop', () => setLaying(false));
      // Let the "laying out" indicator paint before a large synchronous layout.
      setTimeout(() => l.run(), n > 900 ? 30 : 0);
      return;
    }
    // Incremental: lay out only new nodes and their neighbours, pinning the neighbours.
    const fresh = cy.collection(newIds.map((id) => cy.getElementById(id)).filter((e) => e.nonempty()));
    if (fresh.empty()) return;
    const hood = fresh.closedNeighborhood().nodes();
    const fixed = hood
      .difference(fresh)
      .map((x: NodeSingular) => ({ nodeId: x.id(), position: { ...x.position() } }));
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
  }, []);

  // ---------------------------------------------------------- sync view → cytoscape
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    viewEdges.current = new Map(view.edges.map((e) => [e.id, e]));
    const want = new Set<string>();
    for (const n of view.nodes) want.add(n.id);
    for (const e of view.edges) want.add(e.id);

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
      for (const e of view.edges) {
        neighbour.set(e.source, e.target);
        neighbour.set(e.target, e.source);
      }
      const ext = cy.extent();
      const newDefs: ElementDefinition[] = [];
      for (const n of view.nodes) {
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
      for (const e of view.edges) {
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

    const total = view.nodes.length;
    if (firstLayout.current && total > 0) {
      firstLayout.current = false;
      runLayout('full');
    } else if (added.length > Math.max(25, total * 0.3) || (removed > total * 0.5 && total > 0)) {
      runLayout('full');
    } else if (added.length > 0) {
      runLayout('incremental', added);
    }
    applyHighlightRef.current();
  }, [view, runLayout]);

  // ---------------------------------------------------------- highlight
  const pulseTimer = useRef<number>();
  const applyHighlight = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.batch(() => {
      cy.elements().removeClass('new used used-end pulse');
      if (!highlight) return;
      cy.nodes().forEach((n) => {
        if (highlight.newNodes.has(n.id())) n.addClass('new');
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
      });
    });
  }, [highlight]);
  const applyHighlightRef = useRef(applyHighlight);
  applyHighlightRef.current = applyHighlight;

  useEffect(() => {
    applyHighlight();
    const cy = cyRef.current;
    if (!cy || !highlight) return;
    // Pulse the new elements a few times, then leave the static accent.
    window.clearInterval(pulseTimer.current);
    let i = 0;
    pulseTimer.current = window.setInterval(() => {
      cy.$('.new').toggleClass('pulse', i % 2 === 0);
      if (++i >= 8) {
        window.clearInterval(pulseTimer.current);
        cy.$('.pulse').removeClass('pulse');
      }
    }, 420);
    const hl = cy.$('.new, .used, .used-end');
    if (hl.nonempty()) {
      const t = setTimeout(() => {
        const eles = hl.closedNeighborhood();
        const bb = eles.boundingBox();
        const zoom = Math.min(1.4, cy.width() / (bb.w + 140), cy.height() / (bb.h + 140));
        cy.animate({ zoom, center: { eles } }, { duration: 450 });
      }, 500);
      return () => {
        clearTimeout(t);
        window.clearInterval(pulseTimer.current);
      };
    }
    return () => window.clearInterval(pulseTimer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [highlight?.at]);

  // ---------------------------------------------------------- selection sync
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.elements(':selected').unselect();
    if (selection?.type === 'node') cy.getElementById(selection.iri).select();
    if (selection?.type === 'edge') {
      const id = [...viewEdges.current.values()].find((v) => v.members.some((m) => m.id === selection.edge.id))?.id;
      if (id) cy.getElementById(id).select();
    }
  }, [selection, view]);

  // Focus requests (from chat sources, inspector links, SPARQL cells).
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
      setTimeout(() => cy.animate({ center: { eles: cy.getElementById(id) }, zoom: Math.max(cy.zoom(), 1.2) }, { duration: 350 }), 300);
    }
  }, [view]);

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
    const hit = cy.nodes().filter((n) => String(n.data('label')).toLowerCase().includes(q) || n.id().toLowerCase().endsWith(q));
    if (hit.empty()) {
      app.notify(`No visible node matches “${search}”.`);
      return;
    }
    const first = hit[0];
    app.select({ type: 'node', iri: first.id() });
    cy.animate({ fit: { eles: hit.length > 1 ? hit : first.closedNeighborhood(), padding: 80 } }, { duration: 350 });
  };

  const hlCounts = highlight ? { nodes: highlight.newNodes.size, edges: highlight.newEdgeCount, used: highlight.usedCount } : null;

  return (
    <>
      <div className="graph-toolbar" role="toolbar" aria-label="Graph controls">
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
        <label className="toggle" title="Clicking a node also loads its neighbours">
          <input type="checkbox" checked={expandOnClick} onChange={(e) => setExpandOnClick(e.target.checked)} />
          Expand on click
        </label>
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
      <div className="graph-wrap">
        <div className="cy" ref={containerRef} aria-label="Knowledge graph" role="img" />
        {legendOpen && <Legend />}
        {highlight && hlCounts && (
          <div className="hl-banner" role="status">
            <span>{highlight.label}</span>
            {(hlCounts.nodes > 0 || hlCounts.edges > 0) && (
              <span className="new-sw">
                +{hlCounts.nodes} nodes, +{hlCounts.edges} edges
              </span>
            )}
            {hlCounts.used > 0 && <span className="used-sw">{hlCounts.used} used</span>}
            <button className="btn small ghost" onClick={app.clearHighlight} aria-label="Clear highlight">
              ✕
            </button>
          </div>
        )}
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
          <button
            className="btn icon-btn"
            onClick={() => setExpanded({ nodes: new Map(), edges: new Map() })}
            aria-label="Collapse expanded neighbours"
            title="Collapse expanded neighbours"
            disabled={expanded.nodes.size === 0}
          >
            ⊖
          </button>
          <button className="btn icon-btn" onClick={() => setLegendOpen((v) => !v)} aria-pressed={legendOpen} aria-label="Legend" title="Legend">
            ?
          </button>
        </div>
        <div className="graph-overlay bl">
          <div className="graph-status">
            {view.nodes.length} nodes · {view.edges.length} edges
            {view.hiddenChunks > 0 && ` · ${view.hiddenChunks} chunks rolled up into files (turn on Structure to see them)`}
            {laying && ' · laying out…'}
          </div>
        </div>
        {loading && view.nodes.length === 0 && <div className="center-msg">Loading graph…</div>}
        {error && (
          <div className="center-msg error" style={{ pointerEvents: 'auto', flexDirection: 'column', gap: 8 }}>
            <div>Couldn't load the graph: {error}</div>
            <button className="btn" onClick={load}>
              Retry
            </button>
          </div>
        )}
        {!loading && !error && view.nodes.length === 0 && <div className="center-msg">Nothing to show. Turn on a layer, or run Sync to ingest your files.</div>}
      </div>
    </>
  );
}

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
        New
      </div>
      <div className="row">
        <span className="sw" style={{ border: '3px double var(--used)' }} />
        Used by answer
      </div>
    </div>
  );
}
