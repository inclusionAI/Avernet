import type { RequestHandler } from 'express';

/** Trusted browser Origins come from host configuration, never Host or forwarded headers. */
export function runRecoverySecurity(trustedOrigins: readonly string[]): RequestHandler {
  const origins = new Set(trustedOrigins.map(value => {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== value || url.hostname.includes('*') || url.username || url.password) {
      throw new Error('Invalid run recovery origin');
    }
    return value;
  }));
  return (req, res, next) => {
    const base = req.baseUrl.toLowerCase();
    if (!(base === '/api/workflows' && /^\/[^/]+\/run-recoveries(?:\/|$)/i.test(req.path))
      && !(base === '/api/runs' && /^\/[^/]+\/(?:rerun|retry|recovery-capabilities)\/?$/i.test(req.path))) return next();
    res.set('Cache-Control', 'no-store');
    res.set('X-Content-Type-Options', 'nosniff');
    res.vary('Origin');
    res.locals.packScriptsCorsHandled = true;
    const supplied = req.rawHeaders.flatMap((key, index, headers) =>
      index % 2 === 0 && key.toLowerCase() === 'origin' ? [headers[index + 1]] : []);
    const origin = supplied[0];
    const allowed = supplied.length === 1 && origins.has(origin);
    if (supplied.length > 1 || (origin !== undefined && !allowed) || (req.method === 'POST' && !allowed)
      || (req.get('sec-fetch-site') === 'cross-site' && !allowed)) {
      res.status(403).json({ code: 'RECOVERY_ORIGIN_REJECTED', message: '请求来源不受信任。' }); return;
    }
    if (allowed) res.set({ 'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Credentials': 'true' });
    if (req.method === 'OPTIONS') {
      const method = req.get('access-control-request-method');
      const requested = (req.get('access-control-request-headers') ?? '').toLowerCase().split(',').map(h => h.trim()).filter(Boolean);
      const headers = ['authorization', 'content-type', 'x-user-id', 'x-user-name', 'x-run-recovery-csrf'];
      if (!allowed || !['GET', 'POST'].includes(method ?? '') || requested.some(h => !headers.includes(h))) {
        res.status(403).json({ code: 'RECOVERY_ORIGIN_REJECTED', message: '跨域预检未通过。' }); return;
      }
      res.set({ 'Access-Control-Allow-Methods': 'GET, POST', 'Access-Control-Allow-Headers': headers.join(', ') });
      res.vary('Access-Control-Request-Method');
      res.vary('Access-Control-Request-Headers');
      res.status(204).end(); return;
    }
    if (req.method === 'POST' && (req.get('x-run-recovery-csrf') !== '1' || !req.is('application/json'))) {
      res.status(403).json({ code: 'RECOVERY_CSRF_REJECTED', message: '缺少操作校验。' }); return;
    }
    res.locals.runRecoverySecured = true;
    next();
  };
}
