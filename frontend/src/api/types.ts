// Types mirror docs/IMPLEMENTATION.md (the shared contract).

export type NodeKind = 'folder' | 'file' | 'chunk' | 'entity' | 'class' | 'question';
export type Layer = 'structure' | 'mentions' | 'similarity' | 'enrichment' | 'questions';
export type ViewLayer = Exclude<Layer, 'questions'>;
export const VIEW_LAYERS: ViewLayer[] = ['structure', 'mentions', 'similarity', 'enrichment'];

export type Status =
  | 'live'
  | 'stale'
  | 'superseded'
  | 'removed'
  | 'orphaned'
  | 'unused'
  | 'rejected'
  | 'pending';

export interface GNode {
  id: string; // IRI
  label: string;
  kind: NodeKind;
  type?: string; // class label
  layer: Layer;
  status: Status | string;
  graph: string;
}

export interface GEdge {
  id: string;
  source: string;
  target: string;
  predicate: string;
  label: string;
  layer: Layer;
  status: Status | string;
  graph: string;
  score?: number;
}

export interface GraphData {
  nodes: GNode[];
  edges: GEdge[];
}

export interface Receipt {
  statement: string;
  quote: string;
  chunk: string;
  file: string;
  status: Status | string;
}

export interface NodeProperty {
  predicate: string;
  label: string;
  value: string;
  is_iri: boolean;
  graph: string;
  status: Status | string;
}

export interface NodeDetail {
  iri: string;
  label: string;
  kind: NodeKind;
  types: string[];
  status: Status | string;
  aliases: string[];
  properties: NodeProperty[];
  incoming: GEdge[];
  outgoing: GEdge[];
  mentioned_in: { chunk: string; file: string }[];
  receipts: Receipt[];
  text?: string;
}

export interface Health {
  ok: boolean;
  offline: boolean;
  model: string;
}

export type Settings = Record<string, string | number | boolean | null> & {
  auto_accept?: boolean;
};

export interface SyncPreview {
  new: { path: string; suggested_predecessors: string[] }[];
  changed: string[];
  deleted: string[];
  unchanged: number;
  estimated_llm_calls: number;
}

export interface Job {
  id: string;
  status: 'running' | 'done' | 'failed';
  progress: number;
  message: string;
  result?: unknown;
}

export interface Enrichment {
  graph_id: string;
  kind: 'query' | 'sync';
  question?: string | null;
  created_at: string;
  review_status: string;
  triple_count: number;
}

export interface EnrichmentDiff {
  graph_id: string;
  nodes: GNode[];
  edges: GEdge[];
}

export interface FileInfo {
  path: string;
  iri: string;
  status: string;
  chunks: number;
  hash: string;
}

export type SparqlResult =
  | { vars: string[]; rows: Record<string, unknown>[] }
  | { boolean: boolean };

export type PurgeCounts = Record<string, number>;

export interface PurgeResult {
  backup_path?: string;
  deleted: Record<string, number>;
}

export type StepStage =
  | 'record'
  | 'try_graph'
  | 'match'
  | 'describe'
  | 'retrieve'
  | 'extract'
  | 'resolve'
  | 'insert'
  | 'sparql'
  | 'answer';

export type AnswerStatus = 'answered' | 'partial' | 'no_data' | 'failed';

export type QueryEvent =
  | { type: 'step'; stage: StepStage | string; message: string }
  | { type: 'sparql'; query: string }
  | { type: 'triples'; graph_id: string; nodes: GNode[]; edges: GEdge[] }
  | {
      type: 'answer';
      status: AnswerStatus;
      text: string;
      /** Why nothing was found (status no_data). */
      reason?: string;
      /** What the question asked that the files do not state (status partial). */
      missing?: string;
      /** Question shape the backend detected (fact, list, why, ...). */
      shape?: string;
      /** Seconds per step: understand, graph, text, search, compose, total. */
      timings?: Record<string, number>;
      /** Background job that stores the new facts from the cited passages (GET /api/jobs/{id}). */
      learn_job?: string | null;
      rows?: Record<string, unknown>[];
      sources: Receipt[];
      used_facts: GEdge[];
      created_graph?: string | null;
    }
  | { type: 'done' }
  | { type: 'error'; message: string };

export interface GraphQuery {
  include_stale: boolean;
  include_questions: boolean;
  layers: ViewLayer[];
}

export interface Api {
  health(): Promise<Health>;
  getSettings(): Promise<Settings>;
  patchSettings(patch: Partial<Settings>): Promise<Settings>;
  syncPreview(): Promise<SyncPreview>;
  syncRun(newVersions: Record<string, string>): Promise<{ job_id: string }>;
  job(id: string): Promise<Job>;
  query(question: string, onEvent: (e: QueryEvent) => void, signal?: AbortSignal): Promise<void>;
  graph(q: GraphQuery): Promise<GraphData>;
  node(iri: string): Promise<NodeDetail>;
  edgeEvidence(s: string, p: string, o: string): Promise<{ receipts: Receipt[] }>;
  enrichments(): Promise<Enrichment[]>;
  enrichment(graphId: string): Promise<EnrichmentDiff>;
  accept(graphId: string): Promise<{ ok: boolean }>;
  reject(graphId: string): Promise<{ ok: boolean }>;
  reviewQueue(): Promise<Enrichment[]>;
  files(): Promise<FileInfo[]>;
  newVersion(newPath: string, oldPath: string): Promise<{ ok: boolean }>;
  sparql(query: string): Promise<SparqlResult>;
  purgePreview(before?: string): Promise<{ counts: PurgeCounts }>;
  purge(before: string | undefined, backup: boolean): Promise<PurgeResult>;
}
