import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import type { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { resolveWorkflowActorId } from '@avernet/clawweb-shared/server/services/workflow-access';
import { Router, type Request, type RequestHandler } from 'express';
import { deleteWorkflowDraft } from '../services/workflow-draft-delete.js';
import { validPackGitId } from '../services/pack-git-prepared.js';
import { PackOperationError } from '../services/pack-operation-service.js';
import { invalidateFacadesReadCache } from './facades.js';
import { workflowsCache } from './workflows-list.js';

/** The host must authenticate and authorize the browser request before dispatch. This is not a runtime retirement API. */
export function createWorkflowManagementDeleteRouter(db: IDatabase, permissions: BotWorkflowPermissionRepository | null): Router {
  const router = Router();
  router.delete('/:workflowId', createWorkflowDraftDeleteHandler(db, permissions, async req => {
    const actorId = resolveWorkflowActorId(req);
    return actorId ? { actorId, isAdmin: req.isAdmin === true } : null;
  }));
  return router;
}

type ResolvePrincipal = (req: Request) => Promise<{ actorId: string; isAdmin: boolean } | null>;

export function createWorkflowDraftDeleteHandler(db: IDatabase, permissions: BotWorkflowPermissionRepository | null,
  resolvePrincipal: ResolvePrincipal): RequestHandler {
  return asyncHandler(async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const workflowId = String(req.params.workflowId);
    if (!validPackGitId(workflowId) || /^__.+__$/.test(workflowId)) { res.status(400).json({ code: 'INVALID_REQUEST' }); return; }
    const retainPack = req.query.retainPack;
    if (retainPack !== undefined && retainPack !== 'true') { res.status(400).json({ code: 'INVALID_REQUEST' }); return; }
    const principal = await resolvePrincipal(req);
    if (!principal?.actorId) { res.status(401).json({ code: 'UNAUTHENTICATED' }); return; }
    if (!permissions || !['mysql', 'zdas', 'sqlite'].includes(db.dbType)) { res.status(503).json({ code: 'UNAVAILABLE' }); return; }
    try {
      const outcome = await deleteWorkflowDraft(db, permissions, { ...principal, workflowId, retainPack: retainPack === 'true' });
      if (outcome !== 'DELETED') {
        res.status(outcome === 'FORBIDDEN' ? 403 : outcome === 'WORKFLOW_NOT_FOUND' ? 404 : 409).json({ code: outcome }); return;
      }
      invalidateFacadesReadCache();
      workflowsCache.invalidate();
      res.json({ ok: true, workflowId });
    } catch (error) {
      if (error instanceof PackOperationError) { res.status(error.status).json({ code: error.code }); return; }
      console.error('[workflows] transaction failed: DRAFT_DELETE_FAILED');
      res.status(500).json({ code: 'DRAFT_DELETE_FAILED' });
    }
  });
}
