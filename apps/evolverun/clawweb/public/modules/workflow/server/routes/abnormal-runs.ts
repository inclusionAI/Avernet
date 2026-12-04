import { createHash } from 'node:crypto';
import { Router, type Request } from 'express';
import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import type { AbnormalRunCursor, AbnormalRunsResponse } from '../../shared/abnormal-runs.js';
import type { createAbnormalRunService } from '../services/abnormal-run-service.js';

type Principal = { actorId: string; isAdmin: boolean };
type Dependencies = {
  service: ReturnType<typeof createAbnormalRunService>;
  /** Supplied by the host's verified auth; never read display cookies/headers here. */
  resolvePrincipal(request: Request): Promise<Principal | null>;
  resolveViewScope(workflowId: string, actorId: string): Promise<RunViewScope>;
  now?: () => number;
};

type PageCursor = AbnormalRunCursor & { observedAt: number; filter: string };
const validText = (value: unknown, max: number): value is string => typeof value === 'string'
  && value.length > 0 && value.length <= max && value.trim() === value && !/[\x00-\x1f\x7f]/.test(value);

function decodeCursor(encoded: string, filter: string, now: number): PageCursor | null {
  if (!/^[a-zA-Z0-9_-]{1,2500}$/.test(encoded)) return null;
  try {
    const cursor = JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8')) as Partial<PageCursor> | null;
    if (!cursor || cursor.filter !== filter) return null;
    const { runId, observedAt, nodeStartedAt } = cursor;
    // This is a persisted VARCHAR(255) key, not user-entered filter text. Never trim it.
    if (typeof runId !== 'string' || [...runId].length > 255
      || typeof observedAt !== 'number' || typeof nodeStartedAt !== 'number'
      || !Number.isSafeInteger(observedAt) || !Number.isSafeInteger(nodeStartedAt)
      || nodeStartedAt < 1 || observedAt < nodeStartedAt || observedAt > now) return null;
    return { runId, nodeStartedAt, observedAt, filter };
  } catch {
    return null;
  }
}

function filterKey(workflowId: string, query: string): string {
  return createHash('sha256').update(JSON.stringify([workflowId, query])).digest('base64url');
}

export function createAbnormalRunsRouter(deps: Dependencies): Router {
  const router = Router();
  router.get('/:workflowId/abnormal-runs', async (req, res) => {
    res.set('Cache-Control', 'no-store');
    try {
      const principal = await deps.resolvePrincipal(req);
      if (!principal?.actorId.trim()) {
        res.status(401).json({ error: 'Authentication required' });
        return;
      }
      const workflowId = req.params.workflowId;
      const { limit: rawLimit, query: rawQuery, cursor: rawCursor } = req.query;
      const limit = rawLimit === undefined ? 20 : typeof rawLimit === 'string' && /^\d{1,2}$/.test(rawLimit) ? Number(rawLimit) : NaN;
      const query = typeof rawQuery === 'string' ? rawQuery.trim() : '';
      if (!validText(workflowId, 255) || !(limit >= 1 && limit <= 50)
        || (rawQuery !== undefined && (typeof rawQuery !== 'string' || rawQuery.length > 120 || (query !== '' && !validText(query, 120))))
        || Object.keys(req.query).some(key => key !== 'limit' && key !== 'query' && key !== 'cursor')) {
        res.status(400).json({ error: 'Invalid abnormal runs query' });
        return;
      }
      const now = Math.floor((deps.now ?? Date.now)() / 1000);
      const filter = filterKey(workflowId, query);
      const cursor = typeof rawCursor === 'string' ? decodeCursor(rawCursor, filter, now) : null;
      if (rawCursor !== undefined && !cursor) {
        res.status(400).json({ error: 'Invalid abnormal runs cursor' });
        return;
      }
      const scope = principal.isAdmin ? 'all' : await deps.resolveViewScope(workflowId, principal.actorId);
      if (scope === 'deny' || (typeof scope !== 'string' && !scope.bots.length)) {
        res.status(403).json({ error: 'No view permission for this workflow' });
        return;
      }
      const observedAt = cursor?.observedAt ?? now;
      const { items, nextCursor, thresholdSeconds } = await deps.service.list({
        workflowId, scope, observedAt, limit, query,
        cursor: cursor && { runId: cursor.runId, nodeStartedAt: cursor.nodeStartedAt },
      });
      const response: AbnormalRunsResponse = {
        observedAt, thresholdSeconds, items,
        nextCursor: nextCursor ? Buffer.from(JSON.stringify({ ...nextCursor, observedAt, filter })).toString('base64url') : null,
      };
      res.json(response);
    } catch {
      // Do not expose errors containing SQL, stored data or identity material.
      res.status(503).json({ error: 'Abnormal runs unavailable' });
    }
  });
  return router;
}
