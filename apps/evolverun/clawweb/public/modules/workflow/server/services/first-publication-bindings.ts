import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { exactText } from '@avernet/clawweb-shared/server/db/exact-text';
import type { WorkflowBindingTargets } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { isExactRolloutIdentifier, isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import { WorkflowDeployHistoryRepository } from '../repositories/workflow-deploy-history-repository.js';

type DraftGrant = {
  permission_id: string; bot_id: string | null; bot_owner_id: string; workflow_id: string; env: string;
  version_mode: string; revision: string;
};

const exactIdentity = (value: unknown): value is string => isExactRolloutIdentifier(value)
  && value.length <= 255 && !/[\u0000-\u001f\u007f-\u009f\s*:\ufffd]/u.test(value);
const identityKey = ({ botId, ownerId }: { botId: string; ownerId: string }) => JSON.stringify([botId, ownerId]);

/** Called after publication evidence validation, still holding the workflow_specs lock shared with draft saves. */
export async function pinFirstPublicationBindings(tx: IDatabase, targets: WorkflowBindingTargets, workflowId: string, deployNumber: number) {
  // Even an inactive deploy in an old Pack disqualifies the workflow. The exact
  // published-version query returns the physical BIGINT as text, unlike insertId.
  const [release, prior] = await new WorkflowDeployHistoryRepository(tx).listPublishedVersions(workflowId, 2);
  if (prior) return;
  if (!release || release.is_active !== 1 || release.deploy_number !== deployNumber || !isRolloutDecimalId(release.release_id)) {
    throw new Error('First workflow publication mismatch');
  }

  const mysql = tx.dialect.driver === 'mysql2';
  const lock = mysql ? ' FOR UPDATE' : '';
  // Keep the indexed lookup, but exclude collation aliases even from the schema probe.
  const exact = (column: string) => `${exactText(tx, column)} = ${exactText(tx, '?')}`;
  const scope = `workflow_id = ? AND ${exact('workflow_id')} AND ${exact('env')} AND can_execute = 1 AND bot_id IS NOT NULL`;
  const scopeParams = [workflowId, workflowId, targets.environment];
  // Inspect only the shape of a private, scoped row. Managed hosts install v171
  // and v173 separately. Never use driver-decoded BIGINTs or retry a failed read.
  const [sample] = await tx.query(`SELECT * FROM bot_workflow_permissions WHERE ${scope} ORDER BY id LIMIT 1${lock}`, scopeParams);
  if (!sample) return; // No executable Bot grant in scope, irrespective of schema version.
  const hasColumn = (column: string) => Object.hasOwn(sample, column);
  if (!['id', 'workflow_id', 'env', 'bot_id', 'bot_owner_id', 'can_execute'].every(hasColumn)) {
    throw new Error('Incomplete workflow grant projection');
  }
  const bindingColumns = ['version_mode', 'binding_enabled', 'binding_revision', 'primary_release_id'];
  const hasPrevious = hasColumn('previous_release_id');
  if (!hasPrevious && !bindingColumns.some(hasColumn)) return;
  if (!bindingColumns.every(hasColumn)) throw new Error('Incomplete workflow binding schema');

  const eligible = `${scope} AND binding_enabled = 1
    AND version_mode = 'follow' AND primary_release_id IS NULL AND binding_revision > 0 AND binding_revision < 9223372036854775807
    ${hasPrevious ? 'AND previous_release_id IS NULL' : ''}`;
  const rows = await tx.query<DraftGrant>(`SELECT CAST(id AS CHAR) AS permission_id, bot_id, bot_owner_id, workflow_id, env,
    version_mode, CAST(binding_revision AS CHAR) AS revision FROM bot_workflow_permissions
    WHERE ${eligible} ORDER BY id${lock}`, scopeParams);
  const grants = rows.flatMap(row => {
    if (row.workflow_id !== workflowId || row.env !== targets.environment || row.version_mode !== 'follow'
      || !exactIdentity(row.bot_id) || !exactIdentity(row.bot_owner_id)
      || !isRolloutDecimalId(row.permission_id) || !isRolloutDecimalId(row.revision)) return [];
    return [{ row, identity: { botId: row.bot_id, ownerId: row.bot_owner_id } }];
  });
  if (!grants.length) return;
  const services = await targets.serviceBots(tx, grants.map(grant => grant.identity));
  const verified = new Set(services.map(identityKey));
  const type = mysql ? 'SIGNED' : 'INTEGER';
  for (const { row, identity } of grants) {
    if (!verified.has(identityKey(identity))) continue;
    const updated = await tx.exec(`UPDATE bot_workflow_permissions SET version_mode = 'lock', primary_release_id = CAST(? AS ${type}),
      binding_revision = binding_revision + 1, gmt_modified = ?
      WHERE id = CAST(? AS ${type}) AND binding_revision = CAST(? AS ${type}) AND ${eligible}
        AND ${exact('bot_id')} AND ${exact('bot_owner_id')}`,
    [release.release_id, tx.dialect.now(), row.permission_id, row.revision, ...scopeParams, row.bot_id, row.bot_owner_id]);
    if (updated.affectedRows !== 1) throw new Error('Service Bot binding update failed');
  }
}
