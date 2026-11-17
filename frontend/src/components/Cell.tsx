import { GRAPH, isIri, shortGraph, shortIri } from '../api/iri';
import { useApp } from '../store';

/** Render a SPARQL/JSON value; IRIs become links that focus the node in the graph. */
export function Cell({ value }: { value: unknown }) {
  const app = useApp();
  let v = value;
  // SPARQL JSON results style: {type, value}
  if (v && typeof v === 'object' && 'value' in (v as Record<string, unknown>)) v = (v as { value: unknown }).value;
  if (v === null || v === undefined) return <span className="hint">—</span>;
  // Named-graph IRIs are labels, not nodes: show them as text.
  if (isIri(v) && v.startsWith(GRAPH))
    return (
      <span className="mono" title={v}>
        graph:{shortGraph(v)}
      </span>
    );
  if (isIri(v))
    return (
      <button className="linkish mono" onClick={() => app.focusNode(v as string)} title={v as string}>
        {shortIri(v as string)}
      </button>
    );
  if (typeof v === 'object') return <span className="mono">{JSON.stringify(v)}</span>;
  return <span>{String(v)}</span>;
}
