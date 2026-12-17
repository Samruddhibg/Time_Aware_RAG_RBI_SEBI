/**
 * api/askStream.js — SSE-over-fetch parser for /api/ask + RegTime REST helpers.
 */

const API_BASE = import.meta.env.VITE_API_URL || '';

export async function* askStream({
  question,
  historical = false,
  mode = 'current',
  asOf = null,
  controller,
}) {
  const signal = controller?.signal;
  const body = { question, historical, mode };
  if (mode === 'as_of' && asOf) {
    body.as_of = asOf;
  }

  const response = await fetch(`${API_BASE}/api/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });

  if (!response.ok) {
    const text = await response.text();
    throw new Error(`API error ${response.status}: ${text}`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();

      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (raw === '[DONE]') return;
        try {
          yield JSON.parse(raw);
        } catch {
          // ignore malformed line
        }
      }
    }
  } finally {
    reader.cancel();
  }
}

export async function submitFeedback({ queryId, rating, comment = null }) {
  const response = await fetch(`${API_BASE}/api/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query_id: queryId, rating, comment }),
  });
  if (!response.ok) throw new Error(`Feedback error ${response.status}`);
  return response.json();
}

async function getJson(path) {
  const r = await fetch(`${API_BASE}${path}`);
  if (!r.ok) throw new Error(`Request failed (${r.status}): ${path}`);
  return r.json();
}

async function postJson(path, body = {}) {
  const r = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`Request failed (${r.status}): ${path}`);
  return r.json();
}

export const fetchLineages = () => getJson('/api/lineages');
export const fetchChanges = (lineage) =>
  getJson(`/api/changes${lineage ? `?lineage=${encodeURIComponent(lineage)}` : ''}`);
export const computeChanges = (useLlm = false) =>
  postJson(`/api/changes/compute?use_llm=${useLlm}`);

export const fetchDocuments = () => getJson('/api/admin/documents');
export const fetchObligations = (verified = null) =>
  getJson(`/api/admin/obligations${verified !== null ? `?verified=${verified}` : ''}`);
export const verifyObligation = (id, verified = true) =>
  postJson(`/api/admin/obligations/${id}/verify`, { verified });

export const fetchSupersessions = () => getJson('/api/admin/supersessions');
export const verifySupersession = (id, verified = true) =>
  postJson(`/api/admin/supersessions/${id}/verify`, { verified });

export const fetchInsightsSummary = () => getJson('/api/insights/summary');
export const getExportUrl = (table) => `${API_BASE}/api/insights/export?table=${table}`;
