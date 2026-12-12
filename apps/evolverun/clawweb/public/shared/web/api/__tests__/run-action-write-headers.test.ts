// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { runActionWriteHeaders } from '../run-action-write-headers.js';
import { api } from '../client.js';

afterEach(() => vi.unstubAllGlobals());
it.each([
  ['/api/evolve/runs/exact/analyze', 'POST'], ['/api/evolve/runs/exact/reset-analysis', 'POST'],
  ['/api/auto-heal/diagnose', 'POST'], ['/api/auto-heal/run', 'POST'], ['/api/runs/exact', 'DELETE'],
])('adds only the exact native write marker: %s %s', (url, method) => {
  expect(runActionWriteHeaders(url, { method, headers: new Headers({ 'X-Custom': 'kept' }) }))
    .toEqual({ 'X-Run-Action-CSRF': '1', 'Content-Type': 'application/json' });
});
it.each([
  ['/api/evolve/runs/exact/analysis-result', 'GET'], ['/api/auto-heal/diagnoses/receipt', 'GET'],
  ['/api/evolve/internal/tasks/task/steps/step/bot-callback', 'POST'], ['/internal/register', 'POST'],
  ['/api/runs/exact/rerun', 'POST'], ['/api/auto-heal/save', 'POST'],
  ['https://foreign.example/api/auto-heal/diagnose', 'POST'], ['/api/runs/exact', 'GET'],
])('does not annotate unrelated, signed or read routes: %s %s', (url, method) => {
  expect(runActionWriteHeaders(url, { method })).toEqual({});
});
it('real native callers carry the marker without body/identity/origin changes', async () => {
  const fetcher = vi.fn(async () => new Response('{}', { headers: { 'Content-Type': 'application/json' } }));
  vi.stubGlobal('fetch', fetcher);
  await api.evolve.analyzeRun('selected');
  await api.evolve.resetAnalysisRun('selected');
  await api.runs.delete('selected');
  await api.autoHeal.diagnose({ flowId: 'selected' });
  for (const [, init] of fetcher.mock.calls as unknown as [string, RequestInit][]) {
    const headers = new Headers(init.headers);
    expect(headers.get('X-Run-Action-CSRF')).toBe('1');
    expect(headers.get('Content-Type')).toBe('application/json');
    expect(headers.has('Origin')).toBe(false);
  }
  expect((fetcher.mock.calls as unknown as [string, RequestInit][])[2][1].body).toBeUndefined();
});
