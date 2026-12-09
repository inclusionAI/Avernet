import { Router, type Request } from 'express';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import { NotificationRepository } from '../repositories/notification-repository.js';
import { isNotificationHash, notificationIdentifier } from '../contracts/notifications.js';

export type NotificationReadDependencies = {
  repository: NotificationRepository;
  db: IDatabase;
  resolvePrincipal(request: Request): Promise<{ actorId: string; isAdmin: boolean } | null>;
  resolveViewScope(workflowId: string, actorId: string): Promise<RunViewScope>;
};
/** Exact run ACL, shared by the enterprise run guard. A Bot ID alone cannot prove ownership. */
export function notificationRunScopeAllows(scope: RunViewScope | null | false | '', origin: unknown): boolean {
  if (scope === 'all') return true;
  const pair = typeof origin === 'string' ? origin.split(':') : [];
  return !!scope && typeof scope === 'object' && pair.length === 2 && !!pair[0] && !!pair[1]
    && scope.bots.some(bot => bot.botId === pair[0] && (bot.ownerId === '*' || bot.ownerId === pair[1]));
}
/** Mount under /api. Browser surface is GET-only; no query identity or new auth token. */
export function createNotificationsRouter(deps: NotificationReadDependencies): Router {
  const router = Router();
  const absent = (res: import('express').Response) => res.status(404).json({ error: 'Run not found', code: 'NOT_FOUND' });
  async function allowed(req: Request, flowId: string, expectedWorkflow?: string): Promise<string | null> {
    if (deps.db.dbType === 'noop') throw new Error('Unavailable');
    const actor = await deps.resolvePrincipal(req);
    if (!actor?.actorId?.trim()) return null;
    const flow = (await deps.db.query<{ workflow_id: unknown; origin_bot_id: unknown }>(
      'SELECT workflow_id, origin_bot_id FROM flow_runs WHERE flow_id = ? LIMIT 1', [flowId]))[0];
    if (typeof flow?.workflow_id !== 'string' || !flow.workflow_id.trim()
      || (expectedWorkflow !== undefined && flow.workflow_id !== expectedWorkflow)) return null;
    const scope = actor.isAdmin ? 'all' : await deps.resolveViewScope(flow.workflow_id, actor.actorId);
    return notificationRunScopeAllows(scope, flow.origin_bot_id) ? flow.workflow_id : null;
  }
  router.get('/runs/:flowId/notifications', async (req, res) => {
    res.set('Cache-Control', 'no-store');
    try {
      let flowId: string;
      try { flowId = notificationIdentifier(req.params.flowId); } catch { absent(res); return; }
      const workflowId = await allowed(req, flowId);
      if (!workflowId) { absent(res); return; }
      const notifications = await deps.repository.listByFlowId(flowId);
      if (notifications.some(item => item.flowId !== flowId || item.workflowId !== workflowId)) { absent(res); return; }
      res.json({ notifications });
    } catch { res.status(503).json({ error: 'Notifications unavailable', code: 'UNAVAILABLE' }); }
  });
  router.get('/notifications/:id', async (req, res) => {
    res.set('Cache-Control', 'no-store');
    try {
      if (!isNotificationHash(req.params.id)) { absent(res); return; }
      // Authorize metadata first: untrusted readers must not load a private
      // snapshot or distinguish corrupt notification contents from a missing run.
      const reference = (await deps.db.query<{ flow_id: string; workflow_id: string }>(
        'SELECT flow_id, workflow_id FROM workflow_notifications WHERE notification_id = ? LIMIT 1', [req.params.id]))[0];
      if (!reference || !await allowed(req, reference.flow_id, reference.workflow_id)) { absent(res); return; }
      const notification = await deps.repository.findById(req.params.id);
      if (!notification || notification.flowId !== reference.flow_id || notification.workflowId !== reference.workflow_id) { absent(res); return; }
      res.json({ notification });
    } catch { res.status(503).json({ error: 'Notifications unavailable', code: 'UNAVAILABLE' }); }
  });
  return router;
}
