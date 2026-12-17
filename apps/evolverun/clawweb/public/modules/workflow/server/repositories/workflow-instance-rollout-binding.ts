import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import {
  isExactWorkflowInstanceRolloutScope,
  type WorkflowInstanceRolloutBinding,
  type WorkflowInstanceRolloutScope,
} from '../contracts/workflow-instance-rollout.js';

type StoredBinding = {
  permission_id: string;
  bot_id: string | null;
  bot_owner_id: string;
  workflow_id: string;
  env: string;
  can_execute: number;
  binding_enabled: number | null;
  version_mode: string | null;
  binding_revision: string | null;
  previous_release_id: string | null;
  primary_release_id: string | null;
};

/**
 * Read only the physical row already associated with a rollout. Requires v173.
 * Unlike legacy permission discovery this never falls back to a different row,
 * wildcard, or environment. This snapshot is not a replacement for a locked
 * read inside the eventual run-admission transaction.
 */
export async function readWorkflowInstanceRolloutBinding(
  db: IDatabase,
  scope: WorkflowInstanceRolloutScope,
): Promise<WorkflowInstanceRolloutBinding | null> {
  if (!isExactWorkflowInstanceRolloutScope(scope)) return null;
  // Cast the parameter, not the indexed column. In MySQL a direct string vs
  // integer comparison can use double precision for adjacent large BIGINTs.
  const idType = db.dialect.driver === 'mysql2' ? 'SIGNED' : 'INTEGER';
  const [row] = await db.query<StoredBinding>(
    `SELECT CAST(id AS CHAR) AS permission_id, bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode,
      CAST(binding_revision AS CHAR) AS binding_revision, CAST(previous_release_id AS CHAR) AS previous_release_id,
      CAST(primary_release_id AS CHAR) AS primary_release_id
     FROM bot_workflow_permissions WHERE id = CAST(? AS ${idType})`,
    [scope.permissionId],
  );
  // A primary-key lookup plus byte-exact identities in JS also excludes matches
  // that a case-folding or trailing-space-insensitive database would allow.
  if (!row || row.permission_id !== scope.permissionId || row.bot_id !== scope.botId || row.bot_owner_id !== scope.ownerId ||
    row.workflow_id !== scope.workflowId || row.env !== scope.env) return null;
  return {
    scope,
    canExecute: row.can_execute === 1,
    enabled: row.binding_enabled === 1,
    mode: row.version_mode === 'follow' || row.version_mode === 'lock' ? row.version_mode : null,
    bindingRevision: row.binding_revision,
    previousReleaseId: row.previous_release_id,
    primaryReleaseId: row.primary_release_id,
  };
}
