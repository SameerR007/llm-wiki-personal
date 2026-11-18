// In-memory mock of the backend, enabled with VITE_MOCK=1.
// Serves the worked example from the spec plus generated filler data, and a fake SSE
// query stream. State is mutable so accept/reject/sync/purge/query visibly change things.
// Append ?mockScale=N to the URL to multiply the filler (viewer scale testing).

import { GRAPH, KG, RES, tail } from './iri';
import type {
  Api,
  Enrichment,
  GEdge,
  GNode,
  Job,
  Layer,
  NodeDetail,
  NodeProperty,
  QueryEvent,
  QuestionRecord,
  Receipt,
  Settings,
} from './types';

// ?mockEmpty=1: no saved questions (empty chat); ?mockNoFiles=1: nothing indexed yet.
const MOCK_FLAGS = new Set(
  typeof location !== 'undefined' ? [...new URLSearchParams(location.search).entries()].filter(([, v]) => v && v !== '0').map(([k]) => k) : [],
);
const MOCK_KB = '/Users/demo/Documents/Work/Helios Analytics/knowledge_base';
let lastSyncAt: string | null = new Date(Date.now() - 2 * 3600 * 1000).toISOString();

const RDF_TYPE = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type';
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');

interface Lit extends NodeProperty {
  subject: string;
}

const nodes = new Map<string, GNode>();
const edges = new Map<string, GEdge>();
const chunkText = new Map<string, string>();
const fileSummary = new Map<string, string>();
const aliases = new Map<string, string[]>();
const literals: Lit[] = [];
const receipts = new Map<string, Receipt[]>(); // edge id -> receipts
const enrichments: Enrichment[] = [];
const enrichDiff = new Map<string, { nodes: string[]; edges: string[] }>();
type MockJob = Job & { started: number; duration?: number; finish?: (j: MockJob) => void };
const jobs = new Map<string, MockJob>();
const questions: QuestionRecord[] = [];
const hiddenAt = new Map<string, string>(); // id -> ISO date it became hidden

let settings: Settings = {
  kb_dir: MOCK_KB,
  auto_accept: true,
  similarity_threshold: 0.75,
  same_file_links: false,
  same_file_threshold: 0.75,
  relevance_floor: 0.5,
  seed_chunks: 3,
  chunks_per_file: 5,
};

function addNode(n: GNode) {
  nodes.set(n.id, n);
  return n;
}
function addEdge(
  source: string,
  predicate: string,
  target: string,
  layer: Layer,
  graph: string,
  extra: Partial<GEdge> = {},
): GEdge {
  const id = `${source}|${predicate}|${target}`;
  const e: GEdge = {
    id,
    source,
    target,
    predicate,
    label: tail(predicate),
    layer,
    status: 'live',
    graph,
    ...extra,
  };
  edges.set(id, e);
  return e;
}

const folders = new Set<string>();
function folder(path: string) {
  const id = RES + 'folder/' + path;
  if (!folders.has(id)) {
    folders.add(id);
    addNode({ id, label: path.split('/').pop()!, kind: 'folder', layer: 'structure', status: 'live', graph: GRAPH + 'source' });
    const parent = path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : null;
    if (parent) addEdge(folder(parent), KG + 'contains', id, 'structure', GRAPH + 'source');
  }
  return id;
}

function entity(name: string, type: string, graph = GRAPH + 'ingest', layer: Layer = 'mentions') {
  const id = RES + 'ent/' + slug(name);
  if (!nodes.has(id)) {
    addNode({ id, label: name, kind: 'entity', type, layer, status: 'live', graph });
    addEdge(id, RDF_TYPE, KG + type, layer, graph, { label: 'a' });
  }
  return id;
}

/** Create a file with chunks; each chunk lists the entity names it mentions. */
function file(path: string, summary: string, chunks: { text: string; mentions: [string, string][] }[]) {
  const dir = path.slice(0, path.lastIndexOf('/'));
  const name = path.split('/').pop()!;
  const fid = RES + 'file/' + slug(name.replace(/\.[^.]+$/, ''));
  const sg = GRAPH + 'source/' + tail(fid);
  const ig = GRAPH + 'ingest/' + tail(fid);
  addNode({ id: fid, label: name, kind: 'file', type: 'Document', layer: 'structure', status: 'live', graph: sg });
  fileSummary.set(fid, summary);
  addEdge(folder(dir), KG + 'contains', fid, 'structure', sg);
  chunks.forEach((c, i) => {
    const cid = RES + 'chunk/' + tail(fid) + '-' + (i + 1);
    addNode({ id: cid, label: `${tail(fid)}-${i + 1}`, kind: 'chunk', layer: 'structure', status: 'live', graph: sg });
    chunkText.set(cid, c.text);
    addEdge(fid, KG + 'hasChunk', cid, 'structure', sg);
    for (const [n, t] of c.mentions) addEdge(cid, KG + 'mentions', entity(n, t), 'mentions', ig);
  });
  return fid;
}

const sim = (a: string, b: string, score: number) =>
  addEdge(RES + 'chunk/' + a, KG + 'possiblyRelatedTo', RES + 'chunk/' + b, 'similarity', GRAPH + 'similarity', {
    score,
    label: `related ${score.toFixed(2)}`,
  });

function classNode(name: string, status = 'live', graph = GRAPH + 'ontology') {
  addNode({ id: KG + name, label: name, kind: 'class', layer: 'mentions', status, graph });
}

function seed() {
  for (const c of ['Person', 'Organization', 'Project', 'Product', 'Technology', 'Event', 'Location', 'Concept']) classNode(c);

  file('Vendors/acme_contract.pdf', 'Hosting contract between Acme Corp and Project Phoenix', [
    {
      text: 'Acme Corp will provide cloud hosting for Project Phoenix at €50,000 per year. Signed by Maria Lopez.',
      mentions: [['Acme Corp', 'Organization'], ['Project Phoenix', 'Project'], ['Maria Lopez', 'Person']],
    },
    {
      text: 'Service levels: 99.9% uptime, support via the Acme Corp helpdesk. Data stays in the EU under GDPR.',
      mentions: [['Acme Corp', 'Organization'], ['GDPR', 'Concept']],
    },
  ]);
  file('Finance/budget_2026.xlsx', 'Budget for 2026 by project and cost line', [
    { text: 'Project | Line | Amount | Owner\nAtlas | Licences | €12,000 | Tom Weber', mentions: [['Project Atlas', 'Project'], ['Tom Weber', 'Person']] },
    { text: 'Project | Line | Amount | Owner\nAtlas | Travel | €4,500 | Tom Weber', mentions: [['Project Atlas', 'Project'], ['Tom Weber', 'Person']] },
    {
      text: 'Project | Line | Amount | Owner\nProject Phoenix | cloud hosting | €50,000 | Maria Lopez',
      mentions: [['Project Phoenix', 'Project'], ['Maria Lopez', 'Person']],
    },
  ]);
  file('Meetings/2026-02-14_acme_sync.md', 'Notes from the February sync with Acme about the Phoenix migration', [
    {
      text: '# Attendees\nMet Priya from Acme about moving Phoenix to AWS before the Berlin offsite in March.',
      mentions: [['Priya Shah', 'Person'], ['Acme Corp', 'Organization'], ['Project Phoenix', 'Project'], ['AWS', 'Technology'], ['Berlin offsite', 'Event'], ['Berlin', 'Location']],
    },
    { text: '# Actions\nPriya to send the migration plan. Maria Lopez to review the hosting costs.', mentions: [['Priya Shah', 'Person'], ['Maria Lopez', 'Person']] },
  ]);
  file('Engineering/phoenix/architecture.md', 'Architecture overview for Project Phoenix on AWS with Kubernetes', [
    { text: '# Overview\nPhoenix runs on Kubernetes in AWS eu-central-1, fronted by an API gateway.', mentions: [['Project Phoenix', 'Project'], ['Kubernetes', 'Technology'], ['AWS', 'Technology']] },
    { text: '# Data\nPostgreSQL holds customer records; backups are encrypted and retained 30 days.', mentions: [['PostgreSQL', 'Technology']] },
    { text: '# Hosting\nProduction hosting is provided by Acme Corp under the 2026 contract.', mentions: [['Acme Corp', 'Organization']] },
  ]);
  file('Engineering/atlas/README.md', 'Project Atlas: internal search tool built by Tom Weber', [
    { text: '# Atlas\nAtlas is an internal search tool. Owner: Tom Weber. Built with PostgreSQL and React.', mentions: [['Project Atlas', 'Project'], ['Tom Weber', 'Person'], ['PostgreSQL', 'Technology'], ['React', 'Technology']] },
  ]);
  file('Vendors/globex_nda.docx', 'Mutual NDA with Globex Inc', [
    { text: 'This mutual non-disclosure agreement is between Globex Inc and our company, effective 1 March 2026.', mentions: [['Globex Inc', 'Organization']] },
  ]);
  // A deleted file, kept with status removed.
  const old = file('Vendors/acme_contract_2025.pdf', 'Old hosting contract with Acme Corp (2025)', [
    { text: 'Acme Corp will provide cloud hosting for Project Phoenix at €42,000 per year.', mentions: [['Acme Corp', 'Organization'], ['Old Vendor Ltd', 'Organization']] },
  ]);
  for (const [id, n] of nodes) {
    if (id === old || id.startsWith(RES + 'chunk/acme_contract_2025')) {
      n.status = 'removed';
      hiddenAt.set(id, '2026-03-01T10:00:00Z');
    }
  }
  const orphan = nodes.get(RES + 'ent/old_vendor_ltd')!;
  orphan.status = 'orphaned';
  hiddenAt.set(orphan.id, '2026-03-01T10:00:00Z');
  for (const e of edges.values()) {
    if (nodes.get(e.source)?.status === 'removed' || nodes.get(e.target)?.status === 'orphaned') e.status = 'stale';
  }

  sim('acme_contract-1', 'budget_2026-3', 0.81);
  sim('acme_contract-1', '2026_02_14_acme_sync-2', 0.77);
  sim('architecture-3', 'acme_contract-1', 0.84);
  sim('architecture-2', 'readme-1', 0.76);

  // Filler for scale.
  const scale = Math.max(0, Number(new URLSearchParams(location.search).get('mockScale') ?? 1));
  const people = ['Lena Fischer', 'Jonas Becker', 'Aisha Khan', 'Marco Rossi', 'Yuki Tanaka', 'Sofia Novak'];
  const tech = ['Terraform', 'Grafana', 'Kafka', 'Redis', 'Python', 'TypeScript'];
  const projs = ['Project Orion', 'Project Atlas', 'Project Phoenix', 'Project Nova'];
  const n = Math.round(12 * scale);
  for (let i = 0; i < n; i++) {
    const p = people[i % people.length];
    const t = tech[(i * 7) % tech.length];
    const pr = projs[i % projs.length];
    const area = ['Notes', 'Engineering/runbooks', 'Meetings', 'Research'][i % 4];
    const chunks = Array.from({ length: 2 + (i % 4) }, (_, k) => ({
      text: `# Section ${k + 1}\n${p} discussed ${t} for ${pr}. Item ${i}-${k}: follow-ups and open questions.`,
      mentions: (k % 2 ? [[p, 'Person'], [t, 'Technology']] : [[pr, 'Project'], [t, 'Technology']]) as [string, string][],
    }));
    file(`${area}/note_${String(i + 1).padStart(3, '0')}.md`, `${p} on ${t} for ${pr}`, chunks);
    if (i > 0 && i % 2 === 0) sim(`note_${String(i + 1).padStart(3, '0')}-1`, `note_${String(i).padStart(3, '0')}-2`, 0.75 + ((i * 13) % 20) / 100);
  }

  // A previous query enrichment and a previous sync, so the timeline isn't empty.
  enrichFromQuestion(
    'q0',
    'Which technologies does Project Phoenix use?',
    '2026-11-10T09:12:00Z',
    () => {
      const g = GRAPH + 'enrich/q0';
      const e1 = addEdge(RES + 'ent/project_phoenix', KG + 'usesTechnology', RES + 'ent/kubernetes', 'enrichment', g);
      const e2 = addEdge(RES + 'ent/project_phoenix', KG + 'usesTechnology', RES + 'ent/aws', 'enrichment', g);
      e1.fact = e2.fact = true;
      e1.statement = RES + 'stmt/q0-1';
      e2.statement = RES + 'stmt/q0-2';
      receipts.set(e1.id, [rc('stmt/q0-1', 'Phoenix runs on Kubernetes in AWS', 'architecture-1', 'Engineering/phoenix/architecture.md')]);
      receipts.set(e2.id, [
        rc('stmt/q0-2', 'Phoenix runs on Kubernetes in AWS eu-central-1', 'architecture-1', 'Engineering/phoenix/architecture.md'),
        rc('stmt/q0-3', 'moving Phoenix to AWS', '2026_02_14_acme_sync-1', 'Meetings/2026-02-14_acme_sync.md'),
      ]);
      return { nodes: [], edges: [e1.id, e2.id] };
    },
    'accepted',
  );
  const rej = enrichFromQuestion(
    'q_rej',
    'Who owns Globex?',
    '2026-11-11T14:02:00Z',
    () => {
      const g = GRAPH + 'enrich/q_rej';
      const e = addEdge(RES + 'ent/globex_inc', KG + 'ownedBy', RES + 'ent/acme_corp', 'enrichment', g);
      e.status = 'rejected';
      receipts.set(e.id, [rc('stmt/qr-1', 'between Globex Inc and our company', 'globex_nda-1', 'Vendors/globex_nda.docx', 'rejected')]);
      return { nodes: [], edges: [e.id] };
    },
    'rejected',
  );
  hiddenAt.set(rej.graph_id, '2026-11-11T14:05:00Z');
  enrichments.push({ graph_id: GRAPH + 'enrich/sync-2026-11-09', kind: 'sync', question: null, created_at: '2026-11-09T08:00:00Z', review_status: 'accepted', triple_count: 42 });
  enrichDiff.set(GRAPH + 'enrich/sync-2026-11-09', { nodes: [RES + 'file/globex_nda'], edges: [] });
  if (!MOCK_FLAGS.has('mockEmpty')) seedQuestions();
}

/** Two earlier questions, as the backend would restore them (GET /api/questions). */
function seedQuestions() {
  const tech = diffOf(GRAPH + 'enrich/q0');
  const techSources = tech.edges.flatMap((e) => (receipts.get(e.id) ?? []).map((r) => ({ ...r, path: r.file })));
  const q0 = newRecord('Which technologies does Project Phoenix use?', '2026-11-10T09:12:00Z');
  Object.assign(q0, {
    status: 'answered',
    steps: [
      { stage: 'record', message: 'Recorded question q0' },
      { stage: 'match', message: 'Question shape: list (graph leads). Entities: Project Phoenix' },
      { stage: 'retrieve', message: 'Read 2 passages from 2 files (best 0.86).' },
      { stage: 'answer', message: 'Answered from 0 fact(s) and 2 passage(s) (1.4s)' },
      { stage: 'learn', message: 'Learning facts from 2 cited passage(s) in the background' },
    ],
    sparql: [`SELECT ?tech WHERE {\n  res:ent/project_phoenix kg:usesTechnology ?t .\n  ?t rdfs:label ?tech .\n}`],
    answer: {
      status: 'answered',
      text: 'Project Phoenix runs on Kubernetes in AWS (eu-central-1).',
      shape: 'list',
      rows: [],
      sources: [
        { statement: null, quote: 'Phoenix runs on Kubernetes in AWS eu-central-1, fronted by an API gateway.', chunk: RES + 'chunk/architecture-1', file: RES + 'file/architecture', path: 'Engineering/phoenix/architecture.md', status: 'live' },
        { statement: null, quote: 'moving Phoenix to AWS', chunk: RES + 'chunk/2026_02_14_acme_sync-1', file: RES + 'file/2026_02_14_acme_sync', path: 'Meetings/2026-02-14_acme_sync.md', status: 'live' },
      ],
      used_facts: [],
      learn_job: 'learn-q0',
      question_id: q0.id,
      timings: { understand: 0.4, graph: 0.5, text: 0.6, compose: 1.4, total: 2.6 },
    },
    learn: { state: 'done', job_id: 'learn-q0', graph_id: 'enrich/q0', nodes: tech.nodes, edges: tech.edges, created: tech.edges.length, reused: 0, changes: tech.edges.map((e) => `New: Project Phoenix --${e.label}--> ${tail(e.target)}`), note: null, pending: false },
    cited_chunks: [
      { chunk: RES + 'chunk/architecture-1', file: RES + 'file/architecture', path: 'Engineering/phoenix/architecture.md' },
      { chunk: RES + 'chunk/2026_02_14_acme_sync-1', file: RES + 'file/2026_02_14_acme_sync', path: 'Meetings/2026-02-14_acme_sync.md' },
    ],
  } satisfies Partial<QuestionRecord>);
  void techSources;
  const q1 = newRecord('Which technologies does Project Phoenix run on?', '2026-11-12T10:05:00Z');
  Object.assign(q1, {
    status: 'answered',
    steps: [
      { stage: 'record', message: 'Recorded question q1' },
      { stage: 'match', message: 'Question shape: list (graph leads). Entities: Project Phoenix' },
      { stage: 'answer', message: 'Answered from 2 fact(s) and 0 passage(s) (1.1s)' },
    ],
    sparql: [],
    answer: {
      status: 'answered',
      text: 'Project Phoenix uses Kubernetes and AWS.',
      shape: 'list',
      rows: [],
      sources: techSources,
      used_facts: tech.edges,
      learn_job: null,
      question_id: q1.id,
      timings: { understand: 0.3, graph: 0.4, text: 0.4, compose: 1.1, total: 1.9 },
    },
    cited_chunks: [],
  } satisfies Partial<QuestionRecord>);
}

function rc(stmt: string, quote: string, chunk: string, file: string, status = 'live'): Receipt {
  return { statement: RES + stmt, quote, chunk: RES + 'chunk/' + chunk, file, status };
}

function enrichFromQuestion(
  qid: string,
  question: string,
  created: string,
  build: () => { nodes: string[]; edges: string[] },
  review: string,
): Enrichment {
  const qIri = RES + 'question/' + qid;
  addNode({ id: qIri, label: question, kind: 'question', layer: 'questions', status: 'live', graph: GRAPH + 'questions' });
  const diff = build();
  const g = GRAPH + 'enrich/' + qid;
  for (const id of diff.edges) addEdge(qIri, KG + 'created', id.split('|')[0], 'questions', GRAPH + 'questions', { label: 'created' });
  const en: Enrichment = { graph_id: g, kind: 'query', question, created_at: created, review_status: review, triple_count: diff.edges.length * 3 + diff.nodes.length * 2 };
  enrichments.push(en);
  enrichDiff.set(g, diff);
  return en;
}

if (import.meta.env.VITE_MOCK === '1' || import.meta.env.VITE_MOCK === 'true') seed();

// ---------------------------------------------------------------- helpers

const visible = (status: string, includeStale: boolean) =>
  includeStale || status === 'live' || status === 'pending';

function diffOf(graphId: string) {
  const d = enrichDiff.get(graphId) ?? { nodes: [], edges: [] };
  return {
    graph_id: graphId,
    nodes: d.nodes.map((i) => nodes.get(i)).filter(Boolean) as GNode[],
    edges: d.edges.map((i) => edges.get(i)).filter(Boolean) as GEdge[],
  };
}

function setReview(graphId: string, status: 'accepted' | 'rejected') {
  const en = enrichments.find((e) => e.graph_id === graphId);
  if (!en) throw new Error('Unknown graph ' + graphId);
  en.review_status = status;
  const d = enrichDiff.get(graphId);
  const s = status === 'accepted' ? 'live' : 'rejected';
  for (const id of d?.nodes ?? []) {
    const n = nodes.get(id);
    if (n && n.graph === graphId) n.status = s;
  }
  for (const id of d?.edges ?? []) {
    const e = edges.get(id);
    if (e) e.status = s;
    for (const r of receipts.get(id) ?? []) r.status = s;
  }
  for (const l of literals) if (l.graph === graphId) l.status = s;
  if (status === 'rejected') hiddenAt.set(graphId, new Date().toISOString());
}

function hiddenItems(before?: string) {
  const cutoff = before ? Date.parse(before) : Infinity;
  const ok = (id: string) => {
    const t = hiddenAt.get(id);
    return t ? Date.parse(t) <= cutoff : !before;
  };
  const counts: Record<string, number> = { stale: 0, superseded: 0, removed: 0, orphaned: 0, unused: 0, rejected: 0 };
  const items: { kind: 'node' | 'edge'; id: string }[] = [];
  for (const n of nodes.values())
    if (n.status in counts && (ok(n.id) || ok(n.graph))) {
      counts[n.status]++;
      items.push({ kind: 'node', id: n.id });
    }
  for (const e of edges.values())
    if (e.status in counts && (ok(e.id) || ok(e.graph) || ok(e.source) || ok(e.target))) {
      counts[e.status]++;
      items.push({ kind: 'edge', id: e.id });
    }
  return { counts, items };
}

// ---------------------------------------------------------------- query stream

let qCounter = 1;

function newRecord(question: string, askedAt = new Date().toISOString()): QuestionRecord {
  const r: QuestionRecord = { id: 'mq-' + Math.random().toString(36).slice(2, 10), question, asked_at: askedAt, status: 'running', steps: [], sparql: [], triples: null, answer: null, learn: null, cited_chunks: [], error: null };
  questions.push(r);
  return r;
}

/** Mirrors the backend's saved question view (app/history.py). */
function recordEvent(r: QuestionRecord, e: QueryEvent) {
  if (e.type === 'step') r.steps.push({ stage: e.stage, message: e.message });
  else if (e.type === 'sparql') r.sparql.push(e.query);
  else if (e.type === 'triples') r.triples = { graph_id: e.graph_id, nodes: e.nodes, edges: e.edges };
  else if (e.type === 'error') r.error = e.message;
  else if (e.type === 'answer') {
    const { type: _t, ...a } = e;
    void _t;
    r.answer = structuredClone(a);
    r.status = e.status;
    r.cited_chunks = e.sources.filter((x) => !x.statement).map((x) => ({ chunk: x.chunk, file: x.file, path: x.path ?? x.file }));
    if (e.learn_job) r.learn = { state: 'running', job_id: e.learn_job };
  } else if (e.type === 'done' && r.status === 'running') r.status = 'failed';
}

async function mockQuery(question: string, emitRaw: (e: QueryEvent) => void, signal?: AbortSignal) {
  const rec = newRecord(question);
  const emit = (e: QueryEvent) => {
    const ev = e.type === 'answer' ? { ...e, question_id: rec.id } : e;
    recordEvent(rec, ev);
    emitRaw(ev);
  };
  const step = async (stage: string, message: string, ms = 450) => {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    emit({ type: 'step', stage, message });
    await sleep(ms);
  };
  const q = question.toLowerCase();
  const qid = 'q' + qCounter++;
  const qIri = RES + 'question/' + qid;
  const autoAccept = settings.auto_accept !== false;
  addNode({ id: qIri, label: question, kind: 'question', layer: 'questions', status: 'live', graph: GRAPH + 'questions' });
  await step('record', `Recorded question as res:question/${qid}`);

  if (q.includes('fail')) {
    await step('try_graph', 'Matched Project Phoenix; no property fits the question.');
    await step('retrieve', 'Read 4 chunks from 2 files.');
    await step('extract', 'Extraction returned no facts that pass the quote check.');
    emit({ type: 'answer', status: 'failed', text: "I couldn't answer this from the extracted facts. Nothing was added.", rows: [], sources: [], used_facts: [] });
    emit({ type: 'done' });
    return;
  }

  if (q.includes('ceo')) {
    // a "not in your files" answer whose reason is based on passages that were checked
    await step('retrieve', 'Text side: 4 passages from 2 files.');
    await step('answer', 'Review: the answer does not address the question (the passages name the CTO, not a CEO).');
    emit({
      type: 'answer', status: 'no_data', text: "Your files don't contain this information.",
      reason: 'The passages name the CTO and the project owner, but no CEO.', rows: [], sources: [], used_facts: [],
      why_evidence: { chunks: [{ chunk: RES + 'chunk/architecture-1', file: RES + 'file/architecture', path: 'Engineering/phoenix/architecture.md' }], facts: [] },
    } as QueryEvent);
    emit({ type: 'done' });
    return;
  }

  const known = ['phoenix', 'acme', 'maria', 'priya', 'atlas', 'kubernetes', 'aws', 'globex', 'tom'];
  if (!known.some((k) => q.includes(k))) {
    await step('match', 'No matching entities or classes in the graph.');
    await step('retrieve', 'Embedding search: best chunk scored 0.31, below the relevance floor 0.50.');
    emit({ type: 'answer', status: 'no_data', text: "Your files don't contain this information.", reason: 'nothing in your files is close enough to the question', rows: [], sources: [], used_facts: [] });
    emit({ type: 'done' });
    return;
  }

  const contractId = RES + 'ent/acme_phoenix_contract';
  // Second question: answered from existing facts only.
  if (nodes.has(contractId) && (q.includes('sign') || q.includes('maria'))) {
    await step('match', 'Matched entity Maria Lopez and class Contract.');
    await step('describe', 'Maria Lopez ← kg:signedBy ← acme_phoenix_contract (Contract).');
    const sparql = `SELECT ?contract ?label WHERE {\n  ?contract a kg:Contract ;\n            kg:signedBy res:ent/maria_lopez ;\n            rdfs:label ?label .\n}`;
    emit({ type: 'sparql', query: sparql });
    await step('sparql', 'SPARQL returned 1 row.');
    await step('answer', 'Writing the answer from the SPARQL rows.');
    const used = [...edges.values()].filter((e) => e.predicate === KG + 'signedBy');
    addEdge(qIri, KG + 'usedFact', contractId, 'questions', GRAPH + 'questions', { label: 'usedFact' });
    emit({
      type: 'answer',
      status: 'answered',
      text: 'Maria Lopez signed one contract: the Acme–Phoenix hosting contract.',
      rows: [{ contract: contractId, label: 'Acme Phoenix hosting contract' }],
      sources: used.flatMap((e) => receipts.get(e.id) ?? []),
      used_facts: used,
    });
    emit({ type: 'done' });
    return;
  }

  // "When"/deadline questions: partly stated (the files give the month, not the day).
  if (/\b(when|deadline)\b/.test(q)) {
    await step('match', 'Question shape: fact (graph leads). Entities: Project Phoenix');
    await step('retrieve', 'Read 2 passages from 1 file (best 0.79).', 600);
    await step('answer', 'Answered from 0 fact(s) and 1 passage(s) (1.3s)');
    emit({
      type: 'answer',
      status: 'partial',
      text: 'The move of Project Phoenix to AWS is planned for March 2026, before the Berlin offsite.',
      missing: 'the exact date of the migration',
      shape: 'fact',
      rows: [],
      sources: [
        { statement: null, quote: 'moving Phoenix to AWS before the Berlin offsite in March', chunk: RES + 'chunk/2026_02_14_acme_sync-1', file: RES + 'file/2026_02_14_acme_sync', path: 'Meetings/2026-02-14_acme_sync.md', status: 'live' },
      ],
      used_facts: [],
      learn_job: null,
      timings: { understand: 0.4, graph: 0.4, text: 0.5, compose: 1.3, total: 2.2 },
    });
    emit({ type: 'done' });
    return;
  }

  // Why/how/summary questions: answered from text passages only; nothing is learned (the graph pane stays closed).
  if (/^\s*(why|how|summari[sz]e)\b/.test(q)) {
    await step('match', 'Question shape: why (text leads). Entities: Project Phoenix, Acme Corp');
    await step('retrieve', 'Read 2 passages from 2 files (best 0.82).', 600);
    await step('answer', 'Answered from 0 fact(s) and 2 passage(s) (1.2s)');
    emit({
      type: 'answer',
      status: 'answered',
      text: 'Phoenix moves to AWS because Acme Corp hosts production there under the 2026 contract, and the February sync agreed to migrate before the Berlin offsite.',
      shape: 'why',
      rows: [],
      sources: [
        { statement: null, quote: 'Production hosting is provided by Acme Corp under the 2026 contract.', chunk: RES + 'chunk/architecture-3', file: RES + 'file/architecture', path: 'Engineering/phoenix/architecture.md', status: 'live' },
        { statement: null, quote: 'moving Phoenix to AWS before the Berlin offsite in March', chunk: RES + 'chunk/2026_02_14_acme_sync-1', file: RES + 'file/2026_02_14_acme_sync', path: 'Meetings/2026-02-14_acme_sync.md', status: 'live' },
      ],
      used_facts: [],
      learn_job: null,
      timings: { understand: 0.4, graph: 0.3, text: 0.5, compose: 1.2, total: 2.1 },
    });
    emit({ type: 'done' });
    return;
  }

  // First question about Phoenix/Acme: answered from a passage and an existing fact; the background
  // learning job then adds the worked-example contract facts (both highlight kinds).
  await step('match', 'Question shape: fact (graph leads). Entities: Project Phoenix, Acme Corp');
  await step('describe', 'Project Phoenix --usesTechnology--> AWS (1 fact). No supplier or cost property yet.');
  await step('retrieve', 'Read 3 passages from 2 files (best 0.88).', 700);
  await step('answer', 'Answered from 1 fact(s) and 2 passage(s) (1.8s)');
  const old = edges.get(`${RES}ent/project_phoenix|${KG}usesTechnology|${RES}ent/aws`);
  const used = old ? [old] : [];
  const passage1 = { statement: null, quote: 'Acme Corp will provide cloud hosting for Project Phoenix at €50,000 per year.', chunk: RES + 'chunk/acme_contract-1', file: RES + 'file/acme_contract', path: 'Vendors/acme_contract.pdf', status: 'live' };
  const passage2 = { statement: null, quote: 'Project Phoenix | cloud hosting | €50,000 | Maria Lopez', chunk: RES + 'chunk/budget_2026-3', file: RES + 'file/budget_2026', path: 'Finance/budget_2026.xlsx', status: 'live' };
  const awsReceipt = (old && receipts.get(old.id)?.[0]) || null;
  const jobId = 'learn-' + qid;
  jobs.set(jobId, {
    id: jobId,
    status: 'running',
    progress: 0,
    message: 'Starting',
    started: Date.now(),
    duration: 2500,
    finish: (j) => {
      const res = learnContract(qid, question, qIri, contractId, autoAccept);
      j.result = res;
      rec.learn = { state: 'done', job_id: jobId, ...structuredClone(res) };
    },
  });
  emit({
    type: 'answer',
    status: 'answered',
    text:
      'Acme Corp provides cloud hosting for Project Phoenix at €50,000 per year (acme_contract.pdf), confirmed by the 2026 budget row. Phoenix runs on AWS.' +
      (autoAccept ? '' : '\n\nNew facts from this answer will wait for review.'),
    shape: 'fact',
    rows: [],
    sources: [passage1, passage2, ...(awsReceipt ? [{ ...awsReceipt, path: awsReceipt.file }] : [])],
    used_facts: used,
    learn_job: jobId,
    timings: { understand: 0.5, graph: 0.6, text: 0.7, compose: 1.8, total: 3.1 },
  });
  await step('learn', 'Learning facts from 2 cited passage(s) in the background', 0);
  emit({ type: 'done' });
}

/** The learning job of the first Phoenix question: the worked-example contract facts. */
function learnContract(qid: string, question: string, qIri: string, contractId: string, autoAccept: boolean) {
  const g = GRAPH + 'enrich/' + qid;
  const status = autoAccept ? 'live' : 'pending';
  const newNodes: string[] = [];
  const newEdges: string[] = [];
  let cid = contractId;
  if (nodes.has(cid)) cid = contractId + '_' + qid;
  if (!nodes.has(KG + 'Contract')) {
    classNode('Contract', status, GRAPH + 'ontology');
    newNodes.push(KG + 'Contract');
  }
  addNode({ id: cid, label: 'Acme Phoenix hosting contract', kind: 'entity', type: 'Contract', layer: 'enrichment', status, graph: g });
  newNodes.push(cid);
  const r1 = rc(`stmt/${qid}-1`, 'Acme Corp will provide cloud hosting for Project Phoenix', 'acme_contract-1', 'Vendors/acme_contract.pdf', status);
  const r3 = rc(`stmt/${qid}-3`, 'Project Phoenix | cloud hosting | €50,000 | Maria Lopez', 'budget_2026-3', 'Finance/budget_2026.xlsx', status);
  const r4 = rc(`stmt/${qid}-4`, 'Signed by Maria Lopez.', 'acme_contract-1', 'Vendors/acme_contract.pdf', status);
  for (const [p, o, rs] of [
    ['a', KG + 'Contract', [r1]],
    ['supplier', RES + 'ent/acme_corp', [r1]],
    ['serves', RES + 'ent/project_phoenix', [r1, r3]],
    ['signedBy', RES + 'ent/maria_lopez', [r4]],
  ] as [string, string, Receipt[]][]) {
    const e = addEdge(cid, p === 'a' ? RDF_TYPE : KG + p, o, 'enrichment', g, { status, label: p, fact: p !== 'a', statement: rs[0].statement ?? undefined });
    receipts.set(e.id, rs);
    newEdges.push(e.id);
  }
  literals.push(
    { subject: cid, predicate: KG + 'annualCost', label: 'annualCost', value: '50000', is_iri: false, graph: g, status },
    { subject: cid, predicate: KG + 'currency', label: 'currency', value: 'EUR', is_iri: false, graph: g, status },
  );
  addEdge(qIri, KG + 'created', cid, 'questions', GRAPH + 'questions', { label: 'created' });
  enrichDiff.set(g, { nodes: newNodes, edges: newEdges });
  enrichments.push({ graph_id: g, kind: 'query', question, created_at: new Date().toISOString(), review_status: autoAccept ? 'accepted' : 'pending', triple_count: 14 });
  const d = diffOf(g);
  return {
    graph_id: g,
    nodes: d.nodes,
    edges: d.edges,
    created: 3,
    reused: 0,
    changes: ['New: Acme Phoenix hosting contract --supplier--> Acme Corp', 'New: Acme Phoenix hosting contract --serves--> Project Phoenix', 'New: Acme Phoenix hosting contract --signedBy--> Maria Lopez'],
    note: null,
    pending: !autoAccept,
  };
}

// ---------------------------------------------------------------- sync

function runSyncJob(_newVersions: Record<string, string>): string {
  const id = 'job-' + Math.random().toString(36).slice(2, 8);
  const job = { id, status: 'running' as const, progress: 0, message: 'Starting', started: Date.now(), result: undefined as unknown };
  jobs.set(id, job);
  return id;
}

function finishSync(job: MockJob) {
  lastSyncAt = new Date().toISOString();
  const stamp = new Date().toISOString();
  const g = GRAPH + 'enrich/sync-' + stamp.slice(0, 19).replace(/[:T]/g, '-');
  const before = new Set(nodes.keys());
  const beforeE = new Set(edges.keys());
  file('Vendors/initech_quote.pdf', 'Quote from Initech for Project Phoenix monitoring', [
    { text: 'Initech offers Grafana-based monitoring for Project Phoenix at €8,000 per year.', mentions: [['Initech', 'Organization'], ['Grafana', 'Technology'], ['Project Phoenix', 'Project']] },
    { text: 'Contact: Priya Shah handles onboarding.', mentions: [['Priya Shah', 'Person']] },
  ]);
  sim('initech_quote-1', 'acme_contract-1', 0.79);
  const status = settings.auto_accept === false ? 'pending' : 'live';
  const nn = [...nodes.keys()].filter((k) => !before.has(k));
  const ne = [...edges.keys()].filter((k) => !beforeE.has(k));
  for (const k of nn) if (status === 'pending') nodes.get(k)!.status = 'pending';
  for (const k of ne) if (status === 'pending') edges.get(k)!.status = 'pending';
  enrichDiff.set(g, { nodes: nn, edges: ne });
  enrichments.push({ graph_id: g, kind: 'sync', question: null, created_at: stamp, review_status: status === 'live' ? 'accepted' : 'pending', triple_count: nn.length * 3 + ne.length });
  job.result = { graph_ids: [g], added: { files: 1, chunks: 2, entities: nn.filter((k) => nodes.get(k)?.kind === 'entity').length } };
}

// ---------------------------------------------------------------- api

const latency = <T>(v: T, ms = 120): Promise<T> => sleep(ms).then(() => structuredClone(v));

export const mockApi: Api = {
  health: () =>
    latency({
      ok: true,
      offline: true,
      model: 'offline (mock)',
      kb_dir: MOCK_KB,
      file_count: MOCK_FLAGS.has('mockNoFiles') ? 0 : [...nodes.values()].filter((n) => n.kind === 'file' && n.status === 'live').length,
      last_sync_at: MOCK_FLAGS.has('mockNoFiles') ? null : lastSyncAt,
    }),
  suggestions: () =>
    latency(
      MOCK_FLAGS.has('mockNoFiles')
        ? { questions: [], source: 'none', generated_at: null, file_count: 0, kb_dir: MOCK_KB }
        : {
            questions: [
              'Who provides cloud hosting for Project Phoenix?',
              'Which contracts did Maria Lopez sign?',
              'Why is Phoenix moving to AWS?',
              'When does the Phoenix migration happen?',
            ],
            source: 'offline',
            generated_at: lastSyncAt,
            file_count: [...nodes.values()].filter((n) => n.kind === 'file' && n.status === 'live').length,
            kb_dir: MOCK_KB,
          },
      300,
    ),
  getSettings: () => latency(settings),
  async patchSettings(patch) {
    settings = { ...settings, ...patch } as Settings;
    return latency(settings);
  },
  syncPreview: () =>
    latency(
      {
        new: [
          { path: 'Vendors/initech_quote.pdf', suggested_predecessors: [] },
          { path: 'Vendors/acme_contract_v2.pdf', suggested_predecessors: ['Vendors/acme_contract.pdf', 'Vendors/acme_contract_2025.pdf'] },
        ],
        changed: ['Engineering/phoenix/architecture.md'],
        deleted: ['Notes/note_001.md'],
        unchanged: [...nodes.values()].filter((n) => n.kind === 'file').length - 2,
        estimated_llm_calls: 9,
      },
      400,
    ),
  syncRun: async (nv) => latency({ job_id: runSyncJob(nv) }),
  async job(id) {
    const j = jobs.get(id);
    if (!j) throw new Error('Unknown job');
    if (j.status === 'running') {
      const p = Math.min(1, (Date.now() - j.started) / (j.duration ?? 3500));
      j.progress = p;
      j.message = j.finish
        ? 'Extracting facts from the cited passages'
        : p < 0.25
          ? 'Scanning and hashing files'
          : p < 0.55
            ? 'Parsing and chunking 2 files'
            : p < 0.85
              ? 'Summaries, mentions and embeddings'
              : 'Similarity links';
      if (p >= 1) {
        (j.finish ?? finishSync)(j);
        j.status = 'done';
        j.message = j.finish ? 'Learned' : 'Sync finished';
      }
    }
    const { started: _s, duration: _d, finish: _f, ...rest } = j;
    void _s, void _d, void _f;
    return latency(rest, 60);
  },
  query: (question, onEvent, signal) => mockQuery(question, onEvent, signal),
  async graph(q) {
    const layers = new Set<string>(q.layers);
    if (q.include_questions) layers.add('questions');
    const es = [...edges.values()].filter((e) => layers.has(e.layer) && visible(e.status, q.include_stale));
    const ids = new Set<string>();
    for (const n of nodes.values()) if (layers.has(n.layer) && visible(n.status, q.include_stale)) ids.add(n.id);
    // Endpoints of included edges are included too, so every edge can be drawn.
    const keep = es.filter((e) => {
      const s = nodes.get(e.source);
      const t = nodes.get(e.target);
      if (!s || !t || !visible(s.status, q.include_stale) || !visible(t.status, q.include_stale)) return false;
      ids.add(s.id);
      ids.add(t.id);
      return true;
    });
    return latency({ nodes: [...ids].map((i) => nodes.get(i)!), edges: keep }, 200);
  },
  async node(iri) {
    const n = nodes.get(iri);
    if (!n) throw new Error('Not found: ' + iri);
    const out = [...edges.values()].filter((e) => e.source === iri);
    const inc = [...edges.values()].filter((e) => e.target === iri);
    const props: NodeProperty[] = [
      { predicate: 'http://www.w3.org/2000/01/rdf-schema#label', label: 'label', value: n.label, is_iri: false, graph: n.graph, status: n.status },
      ...literals.filter((l) => l.subject === iri).map(({ subject: _x, ...l }) => (void _x, l)),
    ];
    if (fileSummary.has(iri)) props.push({ predicate: KG + 'summary', label: 'summary', value: fileSummary.get(iri)!, is_iri: false, graph: n.graph.replace('/source/', '/ingest/'), status: 'live' });
    if (n.kind === 'file') {
      props.push({ predicate: KG + 'contentHash', label: 'contentHash', value: 'sha256:' + (tail(iri).length * 2654435761).toString(16).padStart(12, '0'), is_iri: false, graph: n.graph, status: 'live' });
      props.push({ predicate: KG + 'mimeType', label: 'mimeType', value: n.label.endsWith('.md') ? 'text/markdown' : n.label.endsWith('.pdf') ? 'application/pdf' : 'application/octet-stream', is_iri: false, graph: n.graph, status: 'live' });
    }
    const mentioned_in = inc
      .filter((e) => e.predicate === KG + 'mentions')
      .map((e) => {
        const f = [...edges.values()].find((x) => x.predicate === KG + 'hasChunk' && x.target === e.source);
        return { chunk: e.source, file: f ? nodes.get(f.source)?.label ?? f.source : '' };
      });
    const detail: NodeDetail = {
      iri,
      label: n.label,
      kind: n.kind,
      types: n.type ? [KG + n.type] : n.kind === 'chunk' ? [KG + 'Chunk'] : n.kind === 'folder' ? [KG + 'Folder'] : n.kind === 'question' ? [KG + 'Question'] : n.kind === 'class' ? ['http://www.w3.org/2002/07/owl#Class'] : [],
      status: n.status,
      aliases: aliases.get(iri) ?? (iri.endsWith('acme_corp') ? ['Acme', 'ACME Corporation'] : iri.endsWith('priya_shah') ? ['Priya'] : []),
      properties: props,
      incoming: inc,
      outgoing: out,
      mentioned_in,
      receipts: [...out, ...inc].flatMap((e) => receipts.get(e.id) ?? []),
      text: chunkText.get(iri),
    };
    return latency(detail, 150);
  },
  edgeEvidence: (s, p, o) => latency({ receipts: receipts.get(`${s}|${p}|${o}`) ?? [] }),
  enrichments: () => latency([...enrichments].sort((a, b) => b.created_at.localeCompare(a.created_at))),
  enrichment: (id) => latency(diffOf(id)),
  async accept(id) {
    setReview(id, 'accepted');
    return latency({ ok: true });
  },
  async reject(id) {
    setReview(id, 'rejected');
    return latency({ ok: true });
  },
  reviewQueue: () => latency(enrichments.filter((e) => e.review_status === 'pending')),
  files: () =>
    latency(
      [...nodes.values()]
        .filter((n) => n.kind === 'file')
        .map((n) => ({
          path: n.label,
          iri: n.id,
          status: n.status,
          chunks: [...edges.values()].filter((e) => e.source === n.id && e.predicate === KG + 'hasChunk').length,
          hash: 'sha256:' + n.id.length.toString(16),
        })),
    ),
  newVersion: () => latency({ ok: true }),
  async sparql(query) {
    if (/^\s*(PREFIX[^\n]*\n\s*)*ASK/i.test(query)) return latency({ boolean: true });
    if (/\b(INSERT|DELETE|DROP|CLEAR|LOAD|CREATE)\b/i.test(query)) throw new Error('Read-only console: updates are not allowed');
    const limit = Number(query.match(/LIMIT\s+(\d+)/i)?.[1] ?? 50);
    const rows = [...edges.values()].slice(0, limit).map((e) => ({ s: e.source, p: e.predicate, o: e.target, g: e.graph }));
    return latency({ vars: ['s', 'p', 'o', 'g'], rows }, 300);
  },
  purgePreview: (before) => latency({ counts: hiddenItems(before).counts }, 250),
  async purge(before, backup) {
    const { counts, items } = hiddenItems(before);
    for (const it of items) (it.kind === 'node' ? nodes : edges).delete(it.id);
    for (const e of [...edges.values()]) if (!nodes.has(e.source) || !nodes.has(e.target)) edges.delete(e.id);
    return latency({ backup_path: backup ? `data/backups/purge-${new Date().toISOString().slice(0, 10)}.nq` : undefined, deleted: counts }, 600);
  },
  questions: (limit = 50) => latency(questions.slice(-limit), 150),
  async question(id) {
    const r = questions.find((q) => q.id === id);
    if (!r) throw new Error('unknown question');
    return latency(r);
  },
  async clearQuestions() {
    const n = questions.length;
    questions.length = 0;
    return latency({ deleted: n });
  },
};
