import { Router, type Response } from 'express';
import { NotificationRepository } from '../../repositories/notification-repository.js';
import { WorkflowNotificationError, notificationObject } from '../../contracts/notifications.js';

function failure(res: Response, error: unknown): void {
  const safe = error instanceof WorkflowNotificationError ? error
    : new WorkflowNotificationError(503, 'NOTIFICATIONS_UNAVAILABLE', 'Notification persistence unavailable');
  res.status(safe.status).json({ error: safe.message, code: safe.code });
}
/** Persistence only. The host must mount this router under its signed internal API. */
export function createInternalNotificationsRouter(repository: NotificationRepository | null): Router {
  const router = Router();
  router.use((_req, res, next) => {
    res.set('Cache-Control', 'no-store');
    if (!repository) { failure(res, new WorkflowNotificationError(503, 'NOTIFICATIONS_UNAVAILABLE', 'Notification persistence unavailable')); return; }
    next();
  });
  router.get('/:id', async (req, res) => {
    try {
      const notification = await repository!.findById(String(req.params.id));
      if (!notification) throw new WorkflowNotificationError(404, 'NOT_FOUND', 'Notification not found');
      res.json({ notification });
    } catch (error) { failure(res, error); }
  });
  router.post('/', async (req, res) => {
    try {
      const body = notificationObject(req.body, ['notification_id', 'flow_id', 'node_id', 'workflow_id', 'snapshot']);
      const notification = await repository!.create({ notificationId: body.notification_id, flowId: body.flow_id,
        nodeId: body.node_id, workflowId: body.workflow_id, snapshot: body.snapshot } as Parameters<NotificationRepository['create']>[0]);
      res.json({ notification });
    } catch (error) { failure(res, error); }
  });
  router.post('/:id/claim', async (req, res) => {
    try {
      const body = notificationObject(req.body, ['target_key', 'attempt_id']);
      res.json(await repository!.claim(String(req.params.id), body.target_key as string, body.attempt_id as string));
    } catch (error) { failure(res, error); }
  });
  router.post('/:id/receipt', async (req, res) => {
    try {
      const body = notificationObject(req.body, ['target_key', 'attempt_id', 'status', 'receipt']);
      const notification = await repository!.receipt(String(req.params.id), body.target_key as string, body.attempt_id as string,
        body.status as Parameters<NotificationRepository['receipt']>[3], body.receipt as Parameters<NotificationRepository['receipt']>[4]);
      res.json({ notification });
    } catch (error) { failure(res, error); }
  });
  return router;
}
