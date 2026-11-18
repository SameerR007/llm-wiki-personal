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
  /** Fact edges carry the rdf:Statement IRI of the fact (matches Receipt.statement of a fact source). */
  fact?: boolean;
  statement?: string;
}

export interface GraphData {
  nodes: GNode[];
  edges: GEdge[];
}

export interface Receipt {
  /** Fact IRI for a source that came from a graph fact; null/empty for a text passage the answer cited. */
  statement: string | null;
  quote: string;
  chunk: string;
  file: string;
  /** File path (answer sources only). */
  path?: string;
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
  problems?: string[];
  /** The knowledge folder (absolute). Older backends omit these three; the UI falls back to settings/files. */
  kb_dir?: string;
  /** Live (indexed) files. */
  file_count?: number;
  last_sync_at?: string | null;
}

/** GET /api/suggestions: starter questions generated from the indexed files (cached per Sync). */
export interface Suggestions {
  questions: string[];
  source: 'llm' | 'offline' | 'fallback' | 'none' | string;
  generated_at: string | null;
  file_count: number;
  kb_dir?: string;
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

export interface AnswerPayload {
  status: AnswerStatus;
  text: string;
  /** Why nothing was found (status no_data). */
  reason?: string;
  /** For a "not in your files" answer: the passages and facts the reason is based on. */
  why_evidence?: { chunks: { chunk: string; file?: string | null; path?: string | null }[]; facts: GEdge[] };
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
  /** Id of the saved question view (GET /api/questions/{id}). */
  question_id?: string;
}

export type QueryEvent =
  | { type: 'step'; stage: StepStage | string; message: string }
  | { type: 'sparql'; query: string }
  | { type: 'triples'; graph_id: string; nodes: GNode[]; edges: GEdge[] }
  | ({ type: 'answer' } & AnswerPayload)
  | { type: 'done' }
  | { type: 'error'; message: string };

/** What the background learning job of a question stored. */
export interface LearnResult {
  state: 'running' | 'done' | 'failed' | 'interrupted';
  job_id?: string;
  graph_id?: string | null;
  nodes?: GNode[];
  edges?: GEdge[];
  created?: number;
  reused?: number;
  changes?: string[];
  note?: string | null;
  pending?: boolean;
}

/** A saved question view (GET /api/questions/{id}); the chat restores its history from these. */
export interface QuestionRecord {
  id: string;
  question: string;
  asked_at: string;
  status: AnswerStatus | 'running' | 'interrupted';
  steps: { stage: string; message: string }[];
  sparql: string[];
  triples?: { graph_id: string; nodes: GNode[]; edges: GEdge[] } | null;
  answer?: AnswerPayload | null;
  learn?: LearnResult | null;
  cited_chunks: { chunk: string; file?: string | null; path?: string | null }[];
  error?: string | null;
}

export interface GraphQuery {
  include_stale: boolean;
  include_questions: boolean;
  layers: ViewLayer[];
}

export interface Api {
  health(): Promise<Health>;
  suggestions(): Promise<Suggestions>;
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
  /** Saved question views, oldest first (full records). */
  questions(limit?: number): Promise<QuestionRecord[]>;
  question(id: string): Promise<QuestionRecord>;
  clearQuestions(): Promise<{ deleted: number }>;
}
