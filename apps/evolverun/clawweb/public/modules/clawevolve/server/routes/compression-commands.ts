import { Router, type Request, type Response } from 'express';
import { CompressionError, type CompressionCommands } from '../contracts/compression-job.js';
import { isContextCompressionSchemaMissing } from '../repositories/context-compression-bench-repository.js';

/** The host verifies the session AND its admin/bench-admin grant. Display cookies are never write credentials. */
export type CompressionLaunchHost = {
  resolveAdmin(request: Request): Promise<string | null>;
  /** The exact, server-configured browser origin. */
  origin: string;
};

function failure(response: Response, error: unknown) {
  if (error instanceof CompressionError) {
    const status = { invalid: 400, unavailable: 503, conflict: 409, busy: 429 }[error.kind];
    response.status(status).json({ message: error.message });
  } else if (isContextCompressionSchemaMissing(error)) {
    response.status(503).json({ message: '实验执行环境未部署，请联系管理员检查实验表和 Worker。' });
  } else {
    response.status(500).json({ message: '实验服务暂时不可用，请重试。' });
  }
}

export function createCompressionCommandsRouter(commands: CompressionCommands, host?: CompressionLaunchHost) {
  const router = Router();
  if (host) {
    const url = new URL(host.origin);
    if (url.origin !== host.origin || !['http:', 'https:'].includes(url.protocol) || host.origin.includes('*')) {
      throw new Error('Invalid compression launch origin');
    }
  }
  router.use((_req, res, next) => { res.set('Cache-Control', 'private, no-store'); next(); });
  router.use(async (req, res, next) => {
    if (host && req.method === 'GET' && !req.isAdmin && !req.isBenchAdmin) {
      try { req.isBenchAdmin = !!(await host.resolveAdmin(req))?.trim(); }
      catch (error) { failure(res, error); return; }
    }
    next();
  });
  router.get('/executor', async (req, res) => {
    try {
      const actor = await host?.resolveAdmin(req);
      const executor = actor?.trim() ? await commands.executor() : null;
      res.json({ available: !!executor, executor });
    } catch (error) { failure(res, error); }
  });
  router.post('/runs', async (req, res) => {
    if (!host) { res.status(503).json({ message: '当前部署只支持查看实验。' }); return; }
    const site = req.get('sec-fetch-site');
    if (req.get('origin') !== host.origin || (site !== undefined && site !== 'same-origin')
      || !req.is('application/json') || req.get('X-ClawWeb-Compression') !== 'v1') {
      res.status(403).json({ message: '请从当前工作台发起实验。' }); return;
    }
    try {
      const actor = (await host.resolveAdmin(req))?.trim();
      if (!actor || actor.length > 128) { res.status(403).json({ message: '需要已认证的平台或评测管理员。' }); return; }
      res.status(202).json(await commands.submit(actor, req.body));
    } catch (error) { failure(res, error); }
  });
  return router;
}
