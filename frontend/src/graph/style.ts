import type cytoscape from 'cytoscape';

const css = (name: string, fallback: string) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

export const ENTITY_CLASSES = ['Person', 'Organization', 'Project', 'Product', 'Technology', 'Event', 'Location', 'Concept'];

export function entityColor(type?: string): string {
  const key = type && ENTITY_CLASSES.includes(type) ? type.toLowerCase() : 'entity';
  return css(`--g-${key}`, '#868e96');
}

export function kindColor(kind: string, type?: string): string {
  if (kind === 'entity') return entityColor(type);
  return css(`--g-${kind}`, '#868e96');
}

export function buildStyle(): cytoscape.StylesheetStyle[] {
  const label = css('--g-label', '#222');
  const labelBg = css('--g-label-bg', '#fff');
  const edge = css('--g-edge', '#bbb');
  const edgeEnrich = css('--g-edge-enrich', '#555');
  const accent = css('--accent', '#e8590c');
  const used = css('--used', '#1c7ed6');
  const why = css('--why', '#8a4fd0');
  const hidden = css('--g-hidden', '#bbb');
  const primary = css('--primary', '#2f5fd0');

  const entityRules: cytoscape.StylesheetStyle[] = ENTITY_CLASSES.map((c) => ({
    selector: `node[kind = "entity"][type = "${c}"]`,
    style: { 'background-color': entityColor(c) },
  }));

  return [
    {
      selector: 'node',
      style: {
        label: 'data(label)',
        'font-size': 10,
        color: label,
        'text-valign': 'bottom',
        'text-margin-y': 3,
        'text-wrap': 'ellipsis',
        'text-max-width': '120px',
        'text-background-color': labelBg,
        'text-background-opacity': 0.75,
        'text-background-padding': '1px',
        'min-zoomed-font-size': 7,
        width: 18,
        height: 18,
        'background-color': entityColor(),
        'border-width': 1,
        'border-color': labelBg,
      },
    },
    {
      selector: 'node[kind = "folder"]',
      style: { shape: 'round-rectangle', width: 26, height: 18, 'background-color': kindColor('folder'), 'font-weight': 600 },
    },
    {
      selector: 'node[kind = "file"]',
      style: { shape: 'rectangle', width: 16, height: 20, 'background-color': kindColor('file') },
    },
    {
      selector: 'node[kind = "chunk"]',
      style: { shape: 'ellipse', width: 8, height: 8, 'background-color': kindColor('chunk'), 'font-size': 8, 'min-zoomed-font-size': 12 },
    },
    ...entityRules,
    {
      selector: 'node[kind = "class"]',
      style: { shape: 'diamond', width: 22, height: 22, 'background-color': kindColor('class'), 'font-style': 'italic' },
    },
    {
      selector: 'node[kind = "question"]',
      style: { shape: 'star', width: 20, height: 20, 'background-color': kindColor('question'), 'text-max-width': '160px' },
    },
    // Non-live: greyed and dashed.
    {
      selector: 'node[status != "live"][status != "pending"]',
      style: { 'background-color': hidden, opacity: 0.55, 'border-style': 'dashed', 'border-width': 1.5, 'border-color': label },
    },
    {
      selector: 'node[status = "pending"]',
      style: { 'border-style': 'dashed', 'border-width': 2, 'border-color': accent },
    },
    {
      selector: 'edge',
      style: {
        width: 1,
        'line-color': edge,
        'curve-style': 'bezier',
        'target-arrow-shape': 'triangle',
        'target-arrow-color': edge,
        'arrow-scale': 0.6,
        opacity: 0.85,
        'font-size': 8,
        color: label,
        'text-background-color': labelBg,
        'text-background-opacity': 0.8,
        'text-background-padding': '1px',
        'min-zoomed-font-size': 9,
        'text-rotation': 'autorotate',
      },
    },
    { selector: 'edge[layer = "structure"]', style: { 'line-color': edge, 'target-arrow-shape': 'none', opacity: 0.6 } },
    { selector: 'edge[layer = "mentions"]', style: { 'line-color': edge, opacity: 0.55, 'arrow-scale': 0.4 } },
    {
      selector: 'edge[layer = "similarity"]',
      style: {
        'line-style': 'dotted',
        'line-color': primary,
        'target-arrow-shape': 'none',
        opacity: 0.6,
        width: 'mapData(score, 0.7, 1, 1, 3)',
      },
    },
    {
      selector: 'edge[layer = "enrichment"]',
      style: { width: 1.6, 'line-color': edgeEnrich, 'target-arrow-color': edgeEnrich, label: 'data(label)', opacity: 1 },
    },
    {
      selector: 'edge[layer = "questions"]',
      style: { 'line-style': 'dashed', 'line-color': kindColor('question'), 'target-arrow-color': kindColor('question'), opacity: 0.7 },
    },
    { selector: 'edge[?isType]', style: { 'line-style': 'dashed', opacity: 0.35, label: '' } },
    { selector: 'edge[count > 1]', style: { width: 'mapData(count, 1, 10, 1, 4)' } },
    {
      selector: 'edge[status != "live"][status != "pending"]',
      style: { 'line-style': 'dashed', 'line-color': hidden, 'target-arrow-color': hidden, opacity: 0.45 },
    },
    { selector: 'edge[status = "pending"]', style: { 'line-style': 'dashed', 'line-color': accent, 'target-arrow-color': accent } },

    // Highlights: new additions (accent), used facts (blue).
    { selector: 'node.new', style: { 'border-width': 3, 'border-color': accent, 'border-style': 'solid', 'z-index': 20 } },
    { selector: 'edge.new', style: { 'line-color': accent, 'target-arrow-color': accent, width: 2.5, opacity: 1, 'z-index': 20, label: 'data(label)' } },
    { selector: 'node.used-end', style: { 'border-width': 3, 'border-color': used, 'border-style': 'double', 'z-index': 19 } },
    { selector: 'node.new.used-end', style: { 'border-color': accent, 'outline-width': 3, 'outline-color': used, 'outline-offset': 1 } as cytoscape.Css.Node },
    { selector: 'edge.used', style: { 'line-color': used, 'target-arrow-color': used, width: 3, opacity: 1, 'z-index': 21, label: 'data(label)' } },
    { selector: 'node.pulse', style: { 'border-width': 7, 'overlay-color': accent, 'overlay-opacity': 0.18, 'overlay-padding': 6 } },
    { selector: 'edge.pulse', style: { width: 5, 'overlay-color': accent, 'overlay-opacity': 0.15, 'overlay-padding': 3 } },
    // What a "not in your files" reason is based on (checked, found not to answer).
    { selector: 'node.why', style: { 'border-width': 3, 'border-color': why, 'border-style': 'dotted', 'z-index': 17 } },
    { selector: 'edge.why', style: { 'line-color': why, 'target-arrow-color': why, width: 2, 'line-style': 'dotted', opacity: 1, 'z-index': 17 } },
    { selector: 'edge.cited', style: { 'line-color': used, 'target-arrow-color': used, width: 2, 'line-style': 'dashed', opacity: 1, 'z-index': 18 } },
    // The source the user clicked: emphasised on top of its question's highlights.
    { selector: 'node.emph', style: { 'border-width': 4, 'border-color': primary, 'border-style': 'solid', 'overlay-color': primary, 'overlay-opacity': 0.16, 'overlay-padding': 8, 'z-index': 40, 'font-weight': 700 } },
    { selector: 'edge.emph', style: { width: 5, 'line-color': primary, 'target-arrow-color': primary, 'overlay-color': primary, 'overlay-opacity': 0.12, 'overlay-padding': 4, label: 'data(label)', 'z-index': 40 } },
    { selector: '.dim', style: { opacity: 0.12 } },

    { selector: 'node:selected', style: { 'border-width': 3, 'border-color': primary, 'border-style': 'solid', 'z-index': 30, 'font-weight': 700 } },
    { selector: 'edge:selected', style: { 'line-color': primary, 'target-arrow-color': primary, width: 3, label: 'data(label)', 'z-index': 30 } },
  ];
}
