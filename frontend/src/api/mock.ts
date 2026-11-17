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
  Receipt,
  Settings,
} from './types';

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
const jobs = new Map<string, Job & { started: number }>();
const hiddenAt = new Map<string, string>(); // id -> ISO date it became hidden

let settings: Settings = {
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

async function mockQuery(question: string, emit: (e: QueryEvent) => void, signal?: AbortSignal) {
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

  // First question about Phoenix/Acme: extraction path, creates the worked-example facts.
  await step('match', 'Matched entities Project Phoenix, Acme Corp.');
  await step('try_graph', 'Described matches (2 hops): no supplier or cost property fits. Falling back to source text.');
  await step('retrieve', 'Seed chunks: acme_contract-1 (0.88), budget_2026-3 (0.74). Expanded to 5 chunks from 2 files.', 700);
  await step('extract', 'Proposed class kg:Contract; properties kg:supplier, kg:serves, kg:annualCost, kg:signedBy.', 800);
  await step('resolve', 'Acme Corp, Project Phoenix, Maria Lopez matched existing entities. 1 new node: acme_phoenix_contract.');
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
  const r2 = rc(`stmt/${qid}-2`, 'at €50,000 per year', 'acme_contract-1', 'Vendors/acme_contract.pdf', status);
  const r3 = rc(`stmt/${qid}-3`, 'Project Phoenix | cloud hosting | €50,000 | Maria Lopez', 'budget_2026-3', 'Finance/budget_2026.xlsx', status);
  const r4 = rc(`stmt/${qid}-4`, 'Signed by Maria Lopez.', 'acme_contract-1', 'Vendors/acme_contract.pdf', status);
  for (const [p, o, rs] of [
    ['a', KG + 'Contract', [r1]],
    ['supplier', RES + 'ent/acme_corp', [r1]],
    ['serves', RES + 'ent/project_phoenix', [r1, r3]],
    ['signedBy', RES + 'ent/maria_lopez', [r4]],
  ] as [string, string, Receipt[]][]) {
    const e = addEdge(cid, p === 'a' ? RDF_TYPE : KG + p, o, 'enrichment', g, { status, label: p });
    receipts.set(e.id, rs);
    newEdges.push(e.id);
  }
  literals.push(
    { subject: cid, predicate: KG + 'annualCost', label: 'annualCost', value: '50000', is_iri: false, graph: g, status },
    { subject: cid, predicate: KG + 'currency', label: 'currency', value: 'EUR', is_iri: false, graph: g, status },
    { subject: cid, predicate: KG + 'service', label: 'service', value: 'cloud hosting', is_iri: false, graph: g, status },
  );
  receipts.set(`${cid}|${KG}annualCost|50000`, [r2, r3]);
  const qe = addEdge(qIri, KG + 'created', cid, 'questions', GRAPH + 'questions', { label: 'created' });
  void qe;
  enrichDiff.set(g, { nodes: newNodes, edges: newEdges });
  enrichments.push({
    graph_id: g,
    kind: 'query',
    question,
    created_at: new Date().toISOString(),
    review_status: autoAccept ? 'accepted' : 'pending',
    triple_count: 14,
  });
  await step('insert', `Inserted 14 triples into graph:enrich/${qid} (${autoAccept ? 'auto-accepted' : 'pending review'}).`);
  emit({ type: 'triples', ...diffOf(g) });
  const sparql = `SELECT ?supplier ?cost WHERE {\n  ?c a kg:Contract ;\n     kg:serves res:ent/project_phoenix ;\n     kg:supplier ?s ;\n     kg:annualCost ?cost .\n  ?s rdfs:label ?supplier .\n}`;
  emit({ type: 'sparql', query: sparql });
  await step('sparql', 'SPARQL returned 1 row.');
  await step('answer', 'Writing the answer from the SPARQL rows and receipts.');
  const used = newEdges.map((i) => edges.get(i)!).filter((e) => e.predicate !== RDF_TYPE);
  // Also used: an older fact from q0.
  const old = edges.get(`${RES}ent/project_phoenix|${KG}usesTechnology|${RES}ent/aws`);
  if (old) used.push(old);
  emit({
    type: 'answer',
    status: 'answered',
    text:
      'Acme Corp provides cloud hosting for Project Phoenix at €50,000 per year (acme_contract.pdf), confirmed by the 2026 budget row.' +
      (autoAccept ? '' : '\n\nThese facts are pending review.'),
    rows: [{ supplier: 'Acme Corp', cost: '50000' }],
    sources: [r1, r2, r3],
    used_facts: used,
    created_graph: g,
  });
  emit({ type: 'done' });
}

// ---------------------------------------------------------------- sync

function runSyncJob(_newVersions: Record<string, string>): string {
  const id = 'job-' + Math.random().toString(36).slice(2, 8);
  const job = { id, status: 'running' as const, progress: 0, message: 'Starting', started: Date.now(), result: undefined as unknown };
  jobs.set(id, job);
  return id;
}

function finishSync(job: Job & { started: number }) {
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
  health: () => latency({ ok: true, offline: true, model: 'offline (mock)' }),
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
      const p = Math.min(1, (Date.now() - j.started) / 3500);
      j.progress = p;
      j.message = p < 0.25 ? 'Scanning and hashing files' : p < 0.55 ? 'Parsing and chunking 2 files' : p < 0.85 ? 'Summaries, mentions and embeddings' : 'Similarity links';
      if (p >= 1) {
        finishSync(j);
        j.status = 'done';
        j.message = 'Sync finished';
      }
    }
    const { started: _s, ...rest } = j;
    void _s;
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
};
