import { Router, type Request, type Response, type RequestHandler } from 'express';
import { parseRecoveryScope, publicItem } from '../services/run-recovery-batch/policy.js';
import { RecoveryBatchError, type RecoveryBatchServiceApi } from '../services/run-recovery-batch/types.js';
import type { DirectRunRecoveryService } from '../services/run-recovery-batch/direct.js';
import type { RunRecoveryPrincipal } from '../services/run-recovery-action.js';

export type RecoveryPrincipalResolver = (req: Request) => Promise<RunRecoveryPrincipal | null>;
const base = '/:workflowId/run-recoveries';
const workflowPattern = /^[A-Za-z0-9_][A-Za-z0-9_.:~-]{0,254}$/;
const batchPattern = /^[a-f0-9-]{36}$/;
const invalid = () => new RecoveryBatchError(400, 'INVALID_RECOVERY_INPUT', '请求参数无效。');

function body(req: Request, expected: string[]) {
  const data: unknown = req.body;
  if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).some(key => !expected.includes(key))) throw invalid();
  return data as Record<string, unknown>;
}

function previewScope(req: Request) {
  const query = new URL(req.originalUrl, 'http://localhost').searchParams;
  const mode = query.get('mode'), from = query.get('from'), to = query.get('to');
  const rounds = query.get('maxRounds'), interval = query.get('intervalSeconds');
  // All five keys must occur exactly once. Do not coerce whitespace, decimals, or alternate integer spellings.
  if (query.size !== 5 || [mode, from, to].includes(null)
    || (rounds !== '1' && rounds !== '2' && rounds !== '3')
    || (interval !== '60' && interval !== '300' && interval !== '600')) throw invalid();
  return parseRecoveryScope({ mode, from, to, maxRounds: Number(rounds), intervalSeconds: Number(interval) });
}

const batchId = (input: unknown): string => {
  if (typeof input !== 'string' || !batchPattern.test(input)) throw invalid();
  return input;
};

function recoveryAdmin(principal: RecoveryPrincipalResolver, unavailableMessage: string) {
  return (handler: (req: Request, res: Response, workflowId: string, actorId: string) => Promise<void>): RequestHandler =>
    async (req, res) => {
      try {
        if (res.locals.runRecoverySecured !== true) throw new RecoveryBatchError(503, 'RECOVERY_UNAVAILABLE', '批量处理暂不可用。');
        const actor = await principal(req);
        if (!actor?.actorId?.trim()) throw new RecoveryBatchError(401, 'RECOVERY_AUTH_REQUIRED', '请登录后再操作。');
        if (actor.isAdmin !== true) throw new RecoveryBatchError(403, 'RECOVERY_ADMIN_REQUIRED', '批量操作需要管理员权限。');
        const workflowId = req.params.workflowId;
        if (typeof workflowId !== 'string' || !workflowPattern.test(workflowId) || /^__.*__$/.test(workflowId)) throw invalid();
        await handler(req, res, workflowId, actor.actorId);
      } catch (error) {
        if (error instanceof RecoveryBatchError) res.status(error.status).json({ code: error.code, message: error.message });
        else res.status(503).json({ code: 'RECOVERY_UNAVAILABLE', message: unavailableMessage });
      }
    };
}

export function createRunRecoveryBatchesRouter(options: { service: RecoveryBatchServiceApi; principal: RecoveryPrincipalResolver }) {
  const router = Router();
  const authorized = recoveryAdmin(options.principal, '批量处理暂不可用，请刷新批次后确认状态。');
  router.get(`${base}/capabilities`, authorized(async (_req, res) => { res.json(await options.service.capabilities()); }));
  const previewReadOnly = options.service.previewReadOnly?.bind(options.service);
  if (previewReadOnly) {
    router.get(`${base}/preview`, authorized(async (req, res, workflow, actor) => {
      const { items, range } = await previewReadOnly(workflow, actor, previewScope(req));
      res.json({ previewOnly: true, items: items.map(publicItem),
        ...(range && { range: { hasMore: range.hasMore } }) });
    }));
  }
  router.post(`${base}/preview`, authorized(async (req, res, workflow, actor) => { res.json(await options.service.preview(workflow, actor, req.body)); }));
  router.post(`${base}/batches`, authorized(async (req, res, workflow, actor) => {
    const { previewId } = body(req, ['previewId']);
    res.json(await options.service.activate(workflow, actor, batchId(previewId)));
  }));
  router.get(`${base}/batches/latest`, authorized(async (_req, res, workflow) => { res.json(await options.service.latest(workflow)); }));
  router.get(`${base}/batches/:batchId`, authorized(async (req, res, workflow) => { res.json(await options.service.get(workflow, batchId(req.params.batchId))); }));
  router.post(`${base}/batches/:batchId/stop`, authorized(async (req, res, workflow) => {
    body(req, []);
    res.json(await options.service.stop(workflow, batchId(req.params.batchId)));
  }));
  return router;
}

/** A host selects this router instead of the durable batch routes. */
export function createDirectRunRecoveryRouter({ principal, service, previewOnlyReason, previewReadOnly }: {
  principal: RecoveryPrincipalResolver;
  service: DirectRunRecoveryService | null;
  previewOnlyReason: string | null;
  previewReadOnly: NonNullable<RecoveryBatchServiceApi['previewReadOnly']>;
}) {
  const router = Router();
  const authorized = recoveryAdmin(principal, '批量请求未确认。若正在发送，请人工核对，勿直接重发。');
  router.get(`${base}/capabilities`, authorized(async (_req, res) => {
    res.json(service ? { allowed: true, directSend: true, singleRoundOnly: true, deliveryMode: 'openclaw-message',
      ...(service.retryInNewSession === true && { retryInNewSession: true }) }
      : { allowed: true, previewOnly: true, previewOnlyReason, entireRange: true });
  }));
  router.get(`${base}/preview`, authorized(async (req, res, workflow, actor) => {
    const { items, range } = await previewReadOnly(workflow, actor, previewScope(req));
    res.json({ previewOnly: true, items: items.map(publicItem), ...(range && { range: { hasMore: range.hasMore } }) });
  }));
  const active = () => {
    if (!service) throw new RecoveryBatchError(503, 'RECOVERY_PREVIEW_ONLY', previewOnlyReason ?? '当前只支持预览。');
    return service;
  };
  router.post(`${base}/preview`, authorized(async (req, res, workflow, actor) => {
    res.json(await active().preview(workflow, actor, req.body));
  }));
  router.post(`${base}/send`, authorized(async (req, res, workflow, actor) => {
    const { snapshot, flowId } = body(req, ['snapshot', 'flowId']);
    if (typeof snapshot !== 'string' || typeof flowId !== 'string' || !workflowPattern.test(flowId)) throw invalid();
    res.json(await active().send(workflow, actor, flowId, snapshot));
  }));
  return router;
}
