import { createHash } from 'node:crypto';
import { Router, type Request } from 'express';
import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import {
  FLOW_THRESHOLD_DEFAULT_SECONDS, isFlowThresholdSeconds,
  type AbnormalRunCursor, type AbnormalRunKind, type AbnormalRunsResponse,
} from '../../shared/abnormal-runs.js';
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

const queryFields = new Set(['limit', 'query', 'cursor', 'kind', 'flowThresholdSeconds']);

function isKind(value: unknown): value is AbnormalRunKind {
  return value === 'all' || value === 'node-long-running' || value === 'flow-no-running-node';
}

function decodeCursor(encoded: string, filter: string, now: number, legacy: boolean): PageCursor | null {
  if (!/^[a-zA-Z0-9_-]{1,2500}$/.test(encoded)) return null;
  try {
    const cursor = JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8')) as (Partial<PageCursor> & { nodeStartedAt?: number }) | null;
    if (!cursor || cursor.filter !== filter) return null;
    const { runId, observedAt } = cursor;
    const sortStartedAt = legacy ? cursor.nodeStartedAt : cursor.sortStartedAt;
    // This is a persisted VARCHAR(255) key, not user-entered filter text. Never trim it.
    if (typeof runId !== 'string' || [...runId].length > 255
      || typeof observedAt !== 'number' || typeof sortStartedAt !== 'number'
      || !Number.isSafeInteger(observedAt) || !Number.isSafeInteger(sortStartedAt)
      || sortStartedAt < 1 || observedAt < sortStartedAt || observedAt > now) return null;
    return { runId, sortStartedAt, observedAt, filter };
  } catch {
    return null;
  }
}

function filterKey(workflowId: string, query: string, kind?: AbnormalRunKind, flowThresholdSeconds?: number): string {
  const filters = kind === undefined ? [workflowId, query] : [workflowId, query, kind, flowThresholdSeconds];
  return createHash('sha256').update(JSON.stringify(filters)).digest('base64url');
}

function encodeCursor(cursor: AbnormalRunCursor, observedAt: number, filter: string, legacy: boolean): string {
  const start = legacy ? { nodeStartedAt: cursor.sortStartedAt } : { sortStartedAt: cursor.sortStartedAt };
  return Buffer.from(JSON.stringify({ ...start, runId: cursor.runId, observedAt, filter })).toString('base64url');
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
      const { limit: rawLimit, query: rawQuery, cursor: rawCursor, kind: rawKind, flowThresholdSeconds: rawFlowThreshold } = req.query;
      const kind = isKind(rawKind) ? rawKind : undefined;
      const includesFlow = kind === 'all' || kind === 'flow-no-running-node';
      const flowThresholdSeconds = rawFlowThreshold === undefined ? FLOW_THRESHOLD_DEFAULT_SECONDS
        : typeof rawFlowThreshold === 'string' && /^\d{1,6}$/.test(rawFlowThreshold) ? Number(rawFlowThreshold) : NaN;
      const limit = rawLimit === undefined ? 20 : typeof rawLimit === 'string' && /^\d{1,2}$/.test(rawLimit) ? Number(rawLimit) : NaN;
      const query = typeof rawQuery === 'string' ? rawQuery.trim() : '';
      if (!validText(workflowId, 255) || !(limit >= 1 && limit <= 50)
        || (rawQuery !== undefined && (typeof rawQuery !== 'string' || rawQuery.length > 120 || (query !== '' && !validText(query, 120))))
        || (rawKind !== undefined && kind === undefined)
        || (rawFlowThreshold !== undefined && (!includesFlow || !isFlowThresholdSeconds(flowThresholdSeconds)))
        || Object.keys(req.query).some(key => !queryFields.has(key))) {
        res.status(400).json({ error: 'Invalid abnormal runs query' });
        return;
      }
      const now = Math.floor((deps.now ?? Date.now)() / 1000);
      const legacy = kind === undefined;
      const filter = filterKey(workflowId, query, kind, includesFlow ? flowThresholdSeconds : undefined);
      const cursor = typeof rawCursor === 'string' ? decodeCursor(rawCursor, filter, now, legacy) : null;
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
      const { nextCursor, ...page } = await deps.service.list({
        workflowId, scope, observedAt, limit, query,
        ...(kind === undefined ? {} : { kind }),
        ...(includesFlow ? { flowThresholdSeconds } : {}),
        cursor: cursor && { runId: cursor.runId, sortStartedAt: cursor.sortStartedAt },
      });
      const response: AbnormalRunsResponse = {
        observedAt, ...page,
        nextCursor: nextCursor ? encodeCursor(nextCursor, observedAt, filter, legacy) : null,
      };
      res.json(response);
    } catch {
      // Do not expose errors containing SQL, stored data or identity material.
      res.status(503).json({ error: 'Abnormal runs unavailable' });
    }
  });
  return router;
}
