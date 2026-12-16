import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import type { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { resolveWorkflowActorId } from '@avernet/clawweb-shared/server/services/workflow-access';
import { Router } from 'express';
import { assertNoUnresolvedLegacyPackOperation } from '../services/legacy-pack-operation-guard.js';
import { validPackGitId } from '../services/pack-git-prepared.js';
import { PackOperationError } from '../services/pack-operation-service.js';
import { invalidateFacadesReadCache } from './facades.js';
import { workflowsCache } from './workflows-list.js';

/** The host must authenticate and authorize the browser request before dispatch. This is not a runtime retirement API. */
export function createWorkflowManagementDeleteRouter(db: IDatabase, permissions: BotWorkflowPermissionRepository | null): Router {
  const router = Router();
  router.delete('/:workflowId', asyncHandler(async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const workflowId = String(req.params.workflowId);
    if (!validPackGitId(workflowId) || /^__.+__$/.test(workflowId)) { res.status(400).json({ code: 'INVALID_REQUEST' }); return; }
    const actorId = resolveWorkflowActorId(req);
    if (!actorId) { res.status(401).json({ code: 'UNAUTHENTICATED' }); return; }
    if (!permissions || !['mysql', 'zdas', 'sqlite'].includes(db.dbType)) { res.status(503).json({ code: 'UNAVAILABLE' }); return; }
    try {
      const outcome = await db.transaction(async tx => {
        const lock = tx.dbType === 'sqlite' ? '' : ' FOR UPDATE';
        const [draft, ...duplicates] = await tx.query<{ id: number; workflow_id: string; pack_id: string | null }>(
          `SELECT id, workflow_id, pack_id FROM workflow_specs WHERE workflow_id = ?${lock}`, [workflowId]);
        // Platform administration is server-verified by the host; it preserves the
        // legacy delete authorization contract and may remove an ACL-less draft.
        // The draft/deployment safety checks below still apply to administrators.
        if (!req.isAdmin && !await permissions.withDatabase(tx).hasExactEditPermission(workflowId, actorId)) return 'FORBIDDEN';
        if (!draft || duplicates.length || draft.workflow_id !== workflowId) return 'WORKFLOW_NOT_FOUND';
        await assertNoUnresolvedLegacyPackOperation(tx, workflowId);
        const history = await tx.query(`SELECT id FROM workflow_deploy_history WHERE workflow_id = ? LIMIT 1${lock}`, [workflowId]);
        if (draft.pack_id !== null || history.length) return 'WORKFLOW_RETIREMENT_REQUIRED';
        const exact = tx.dbType === 'sqlite' ? 'workflow_id COLLATE BINARY = ?' : 'BINARY workflow_id = BINARY ?';
        for (const table of ['facade_bindings', 'bot_workflow_permissions', 'workflow_notification_configs', 'http_callback_configs']) {
          await tx.exec(`DELETE FROM ${table} WHERE workflow_id = ? AND ${exact}`, [workflowId, workflowId]);
        }
        const removed = await tx.exec('DELETE FROM workflow_specs WHERE id = ? AND workflow_id = ?', [draft.id, workflowId]);
        if (removed.affectedRows !== 1) throw new Error('Draft delete failed');
        return 'DELETED';
      });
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
  }));
  return router;
}
