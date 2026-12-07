import type { Request, RequestHandler } from 'express';

/** Only the legacy browser surface; signed /internal and plugin routes are untouched. */
export function isRunActionRequest(req: Pick<Request, 'path' | 'method'>): boolean {
  return /^\/api\/evolve\/runs\/[^/]+\/(?:analyze|reset-analysis|analysis-result|analysis-progress)\/?$/i.test(req.path)
    || /^\/api\/evolve\/runs\/eligible-bots\/?$/i.test(req.path)
    || /^\/api\/auto-heal\/(?:diagnose|run|diagnoses\/[^/]+)\/?$/i.test(req.path)
    || /^\/api\/runs\/[^/]+\/action-capabilities\/?$/i.test(req.path)
    || (['DELETE', 'OPTIONS'].includes(req.method) && /^\/api\/runs\/[^/]+\/?$/i.test(req.path));
}

/** Mount before permissive host CORS. No Host/forwarded-header origin inference. */
export function runActionSecurity(trustedOrigins: readonly string[]): RequestHandler {
  const origins = new Set(trustedOrigins.map(value => {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== value || url.hostname.includes('*') || url.username || url.password) {
      throw new Error('Invalid run action origin');
    }
    return value;
  }));
  return (req, res, next) => {
    if (!isRunActionRequest(req)) return next();
    res.set({ 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
    res.vary('Origin');
    res.locals.packScriptsCorsHandled = true;
    const values = (name: string) => req.rawHeaders.flatMap((key, i, all) =>
      i % 2 === 0 && key.toLowerCase() === name ? [all[i + 1]] : []);
    const supplied = values('origin');
    const allowed = supplied.length === 1 && origins.has(supplied[0]);
    const write = ['POST', 'DELETE'].includes(req.method);
    if (supplied.length > 1 || (supplied.length && !allowed) || (write && !allowed)
      || (req.get('sec-fetch-site') === 'cross-site' && !allowed)) {
      res.status(403).json({ code: 'RUN_ACTION_ORIGIN_REJECTED' }); return;
    }
    if (allowed) res.set({ 'Access-Control-Allow-Origin': supplied[0], 'Access-Control-Allow-Credentials': 'true' });
    if (req.method === 'OPTIONS') {
      const headers = ['authorization', 'content-type', 'x-run-action-csrf', 'x-user-id', 'x-user-name'];
      const requested = (req.get('access-control-request-headers') ?? '').toLowerCase().split(',').map(h => h.trim()).filter(Boolean);
      if (!allowed || !['GET', 'POST', 'DELETE'].includes(req.get('access-control-request-method') ?? '')
        || requested.some(header => !headers.includes(header))) {
        res.status(403).json({ code: 'RUN_ACTION_ORIGIN_REJECTED' }); return;
      }
      res.vary('Access-Control-Request-Method'); res.vary('Access-Control-Request-Headers');
      res.set({ 'Access-Control-Allow-Methods': 'GET, POST, DELETE', 'Access-Control-Allow-Headers': headers.join(', ') });
      res.status(204).end(); return;
    }
    if (write && (values('x-run-action-csrf').length !== 1 || req.get('x-run-action-csrf') !== '1' || req.get('content-type')?.split(';', 1)[0].trim().toLowerCase() !== 'application/json')) {
      res.status(403).json({ code: 'RUN_ACTION_CSRF_REJECTED' }); return;
    }
    res.locals.runActionSecured = true;
    next();
  };
}

/** Authenticate first, then let the action adapter parse a bounded JSON body. */
export function withoutRunActionBodyParsing(parser: RequestHandler): RequestHandler {
  return (req, res, next) => isRunActionRequest(req) ? next() : parser(req, res, next);
}
