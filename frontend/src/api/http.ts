import type { Api, QueryEvent } from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      if (j && (j.detail || j.message)) msg = String(j.detail ?? j.message);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

const qs = (params: Record<string, string | boolean | undefined>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined) u.set(k, String(v));
  return u.toString();
};

// graph ids may be full IRIs; encode as one path segment.
const gid = (id: string) => encodeURIComponent(id);

/** Parse an SSE stream delivered as the body of a POST response. */
export async function readSSE(res: Response, onEvent: (e: QueryEvent) => void): Promise<void> {
  if (!res.body) throw new Error('No response body');
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  const flush = (block: string) => {
    const data = block
      .split(/\r?\n/)
      .filter((l) => l.startsWith('data:'))
      .map((l) => l.slice(5).replace(/^ /, ''))
      .join('\n');
    if (!data) return;
    try {
      onEvent(JSON.parse(data) as QueryEvent);
    } catch {
      onEvent({ type: 'error', message: `Unparseable event: ${data.slice(0, 200)}` });
    }
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.search(/\r?\n\r?\n/)) >= 0) {
      const block = buf.slice(0, idx);
      buf = buf.slice(idx).replace(/^\r?\n\r?\n/, '');
      flush(block);
    }
  }
  if (buf.trim()) flush(buf);
}

export const httpApi: Api = {
  health: () => req('GET', '/health'),
  suggestions: () => req('GET', '/suggestions'),
  getSettings: () => req('GET', '/settings'),
  patchSettings: (patch) => req('PATCH', '/settings', patch),
  syncPreview: () => req('POST', '/sync/preview'),
  syncRun: (new_versions) => req('POST', '/sync/run', { new_versions }),
  job: (id) => req('GET', `/jobs/${encodeURIComponent(id)}`),
  async query(question, onEvent, signal) {
    const res = await fetch('/api/query', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({ question }),
      signal,
    });
    if (!res.ok) throw new ApiError(res.status, `${res.status} ${res.statusText}`);
    await readSSE(res, onEvent);
  },
  graph: (q) =>
    req(
      'GET',
      `/graph?${qs({
        include_stale: q.include_stale,
        include_questions: q.include_questions,
        layers: q.layers.join(','),
      })}`,
    ),
  node: (iri) => req('GET', `/node?${qs({ iri })}`),
  edgeEvidence: (s, p, o) => req('GET', `/edge/evidence?${qs({ s, p, o })}`),
  enrichments: () => req('GET', '/enrichments'),
  enrichment: (id) => req('GET', `/enrichments/${gid(id)}`),
  accept: (id) => req('POST', `/enrichments/${gid(id)}/accept`),
  reject: (id) => req('POST', `/enrichments/${gid(id)}/reject`),
  reviewQueue: () => req('GET', '/review-queue'),
  files: () => req('GET', '/files'),
  newVersion: (new_path, old_path) => req('POST', '/files/new-version', { new_path, old_path }),
  sparql: (query) => req('POST', '/sparql', { query }),
  purgePreview: (before) => req('POST', '/purge/preview', before ? { before } : {}),
  purge: (before, backup) => req('POST', '/purge', before ? { before, backup } : { backup }),
  questions: (limit = 50) => req('GET', `/questions?${qs({ limit: String(limit), full: true })}`),
  question: (id) => req('GET', `/questions/${encodeURIComponent(id)}`),
  clearQuestions: () => req('DELETE', '/questions'),
};
