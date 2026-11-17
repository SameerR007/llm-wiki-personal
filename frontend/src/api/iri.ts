import type { NodeKind } from './types';

export const KG = 'http://kg.local/ontology#';
export const RES = 'http://kg.local/resource/';
export const GRAPH = 'http://kg.local/graph/';

const PREFIXES: [string, string][] = [
  [KG, 'kg:'],
  [RES, 'res:'],
  [GRAPH, 'graph:'],
  ['http://www.w3.org/1999/02/22-rdf-syntax-ns#', 'rdf:'],
  ['http://www.w3.org/2000/01/rdf-schema#', 'rdfs:'],
  ['http://www.w3.org/2004/02/skos/core#', 'skos:'],
  ['http://www.w3.org/ns/prov#', 'prov:'],
  ['http://www.w3.org/2002/07/owl#', 'owl:'],
  ['http://www.w3.org/2001/XMLSchema#', 'xsd:'],
];

/** Shorten an IRI with the project's well-known prefixes. */
export function shortIri(iri: string): string {
  for (const [ns, p] of PREFIXES) if (iri.startsWith(ns)) return p + iri.slice(ns.length);
  return iri;
}

/** Last readable segment of an IRI, used as a fallback label. */
export function tail(iri: string): string {
  const m = iri.match(/[#/]([^#/]+)\/?$/);
  return decodeURIComponent(m ? m[1] : iri);
}

/** Guess a node kind from its IRI (used for neighbours we only know by IRI). */
export function guessKind(iri: string): NodeKind {
  if (iri.startsWith(RES + 'folder/')) return 'folder';
  if (iri.startsWith(RES + 'file/')) return 'file';
  if (iri.startsWith(RES + 'chunk/')) return 'chunk';
  if (iri.startsWith(RES + 'question/')) return 'question';
  if (iri.startsWith(KG)) return 'class';
  return 'entity';
}

export function shortGraph(g: string): string {
  return g.startsWith(GRAPH) ? g.slice(GRAPH.length) : shortIri(g);
}

export const isIri = (v: unknown): v is string => typeof v === 'string' && /^(https?|urn):/.test(v);
