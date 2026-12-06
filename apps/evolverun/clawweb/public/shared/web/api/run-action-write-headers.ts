/** Native browser callers only. No identity/origin synthesis and no plugin/callback changes. */
export function runActionWriteHeaders(url: string, init?: RequestInit): Record<string, string> {
  const headers: Record<string, string> = {};
  const method = (init?.method ?? 'GET').toUpperCase();
  const path = url.split(/[?#]/, 1)[0];
  const action = method === 'POST' && (/^\/api\/evolve\/runs\/[^/]+\/(?:analyze|reset-analysis)\/?$/.test(path)
    || /^\/api\/auto-heal\/(?:diagnose|run)\/?$/.test(path))
    || method === 'DELETE' && /^\/api\/runs\/[^/]+\/?$/.test(path);
  if (action) {
    headers['X-Run-Action-CSRF'] = '1';
    headers['Content-Type'] = 'application/json';
  }
  return headers;
}
