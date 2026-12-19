import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import type { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { resolveWorkflowActorId } from '@avernet/clawweb-shared/server/services/workflow-access';
import { Router } from 'express';
import { PackOperationError } from '../services/pack-operation-service.js';
import { readWorkflowDefinitionRestoreToken, restoreWorkflowDefinition, WorkflowDefinitionRestoreError } from '../services/workflow-definition-restore.js';
import { validPackGitId } from '../services/pack-git-prepared.js';
import { captureApiError } from './error-log-format.js';
import { workflowsCache } from './workflows-list.js';

/** The host must independently authenticate the principal and enforce browser CSRF before mounting. */
export function createWorkflowRestoreRouter(db: IDatabase, permissions: BotWorkflowPermissionRepository | null): Router {
  const router = Router();
  const path = '/:workflowId/history/by-deploy/:deployNumber/restore';
  const handle = asyncHandler(async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const workflowId = String(req.params.workflowId);
    const segment = String(req.params.deployNumber);
    const deployNumber = Number(segment);
    const write = req.method === 'POST';
    const expectedDraftToken: unknown = req.body?.expectedDraftToken;
    if (!validPackGitId(workflowId) || /^__.+__$/.test(workflowId) || !/^[1-9]\d*$/.test(segment)
      || !Number.isSafeInteger(deployNumber) || (write && (!req.body || Object.keys(req.body).length !== 1
        || typeof expectedDraftToken !== 'string' || !/^[a-f0-9]{64}$/.test(expectedDraftToken)))) {
      res.status(400).json({ code: 'INVALID_REQUEST' }); return;
    }
    const actorId = resolveWorkflowActorId(req);
    if (!actorId) { res.status(401).json({ code: 'UNAUTHENTICATED' }); return; }
    if (!permissions || !['mysql', 'zdas', 'sqlite'].includes(db.dbType)) { res.status(503).json({ code: 'UNAVAILABLE' }); return; }
    const input = { workflowId, deployNumber, actorId };
    try {
      if (write && typeof expectedDraftToken === 'string') {
        const receipt = await restoreWorkflowDefinition(db, permissions, { ...input, expectedDraftToken });
        workflowsCache.invalidate();
        res.status(201).json(receipt);
      } else {
        res.json(await readWorkflowDefinitionRestoreToken(db, permissions, input));
      }
    } catch (error) {
      if (error instanceof WorkflowDefinitionRestoreError || error instanceof PackOperationError) {
        res.status(error.status).json({ code: error.code }); return;
      }
      console.error('[workflows] definition restore failed:', captureApiError(res, error));
      res.status(500).json({ code: 'RESTORE_FAILED' });
    }
  });
  router.get(path, handle);
  router.post(path, handle);
  return router;
}
