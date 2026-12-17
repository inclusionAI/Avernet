import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { BotWorkflowPermissionRepository } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { deleteWorkflowAutomationSettings } from './task-guard/auto-analysis-settings.js';
import { assertNoUnresolvedLegacyPackOperation } from './legacy-pack-operation-guard.js';

type Draft = { id: number; workflow_id: string; pack_id: string | null; version: number | null };
type DeleteInput = { workflowId: string; actorId: string; isAdmin: boolean; retainPack: boolean };

// Creation and cloning provision wf/<id> before publication. Discarding the
// database draft never deletes that ref, its files, or any deployment tag.
async function canDiscardDraft(tx: IDatabase, draft: Draft, lock: string): Promise<boolean> {
  const id = draft.workflow_id;
  // Older saved Packs can have a NULL binding. Check references for them too.
  if (draft.pack_id !== null && draft.pack_id !== id) return false;
  if (draft.version !== null && draft.version !== 0) return false;
  const shared = await tx.query('SELECT 1 FROM workflow_specs WHERE pack_id = ? AND id <> ? LIMIT 1', [id, draft.id]);
  if (shared.length) return false;
  const released = await tx.query(`SELECT 1 FROM workflow_deploy_history WHERE pack_id = ? LIMIT 1${lock}`, [id]);
  if (released.length) return false;
  for (const table of ['flow_runs', 'scheduled_triggers', 'webhook_triggers']) {
    const references = await tx.query(`SELECT 1 FROM ${table} WHERE workflow_id = ? LIMIT 1${lock}`, [id]);
    if (references.length) return false;
  }
  return true;
}

/** The host supplies the verified principal. Admin bypasses only the edit ACL. */
export async function deleteWorkflowDraft(db: IDatabase, permissions: BotWorkflowPermissionRepository, input: DeleteInput) {
  const { workflowId, actorId, isAdmin, retainPack } = input;
  return db.transaction(async tx => {
    const lock = tx.dbType === 'sqlite' ? '' : ' FOR UPDATE';
    const [draft, ...duplicates] = await tx.query<Draft>(
      `SELECT id, workflow_id, pack_id, version FROM workflow_specs WHERE workflow_id = ?${lock}`, [workflowId]);
    if (!isAdmin && !await permissions.withDatabase(tx).hasExactEditPermission(workflowId, actorId)) return 'FORBIDDEN';
    if (!draft || duplicates.length || draft.workflow_id !== workflowId) return 'WORKFLOW_NOT_FOUND';
    await assertNoUnresolvedLegacyPackOperation(tx, workflowId);
    const history = await tx.query(`SELECT id FROM workflow_deploy_history WHERE workflow_id = ? LIMIT 1${lock}`, [workflowId]);
    if (history.length) return 'WORKFLOW_RETIREMENT_REQUIRED';
    if (retainPack) {
      if (!await canDiscardDraft(tx, draft, lock)) return 'WORKFLOW_RETIREMENT_REQUIRED';
    } else if (draft.pack_id !== null) return 'WORKFLOW_RETIREMENT_REQUIRED';
    const exact = tx.dbType === 'sqlite' ? 'workflow_id COLLATE BINARY = ?' : 'BINARY workflow_id = BINARY ?';
    for (const table of ['facade_bindings', 'bot_workflow_permissions', 'workflow_notification_configs', 'http_callback_configs']) {
      await tx.exec(`DELETE FROM ${table} WHERE workflow_id = ? AND ${exact}`, [workflowId, workflowId]);
    }
    await deleteWorkflowAutomationSettings(tx, workflowId);
    const removed = await tx.exec('DELETE FROM workflow_specs WHERE id = ? AND workflow_id = ?', [draft.id, workflowId]);
    if (removed.affectedRows !== 1) throw new Error('Draft delete failed');
    return 'DELETED';
  });
}
