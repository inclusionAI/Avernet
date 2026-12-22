import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isMissingLegacyTable } from './legacy-retry-write-fence.js';
import type { WorkflowDeployHistoryRow } from './workflow-deploy-history-repository.js';

// SQLite transactions already use BEGIN IMMEDIATE. MySQL locking reads use the
// current row, not a repeatable-read snapshot established by the host.
const lock = (tx: IDatabase, write: boolean) => write && tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
const idType = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? 'SIGNED' : 'INTEGER';

export type Grant = {
  permission_id: string; bot_id: string | null; bot_owner_id: string; workflow_id: string; env: string;
  can_execute: number; binding_enabled: number | null; version_mode: string | null;
  binding_revision: string | null; previous_release_id: string | null; primary_release_id: string | null;
};

export type Deployment = Pick<WorkflowDeployHistoryRow,
  'workflow_id' | 'action' | 'pack_id' | 'deploy_number' | 'version' | 'tag_name' | 'spec_json'> & { release_id: string };
type FollowDeployment = Deployment & Pick<WorkflowDeployHistoryRow, 'from_deploy_number'>;
const deploymentFields = `CAST(id AS CHAR) AS release_id, workflow_id, action,
    pack_id, deploy_number, version, tag_name, spec_json`;

// Cast IDs in both directions: no driver BIGINT rounding and no approximate
// MySQL comparison of a decimal string to an indexed integer primary key.
export async function readLaunchGrant(tx: IDatabase, permissionId: string, write: boolean) {
  const [row] = await tx.query<Grant>(`SELECT CAST(id AS CHAR) AS permission_id, bot_id, bot_owner_id, workflow_id, env,
    can_execute, binding_enabled, version_mode, CAST(binding_revision AS CHAR) AS binding_revision,
    CAST(previous_release_id AS CHAR) AS previous_release_id, CAST(primary_release_id AS CHAR) AS primary_release_id
    FROM bot_workflow_permissions WHERE id = CAST(? AS ${idType(tx)})${lock(tx, write)}`, [permissionId]);
  return row;
}

export async function readLaunchDeployment(tx: IDatabase, releaseId: string, write: boolean) {
  const [row] = await tx.query<Deployment>(`SELECT ${deploymentFields} FROM workflow_deploy_history
    WHERE id = CAST(? AS ${idType(tx)})${lock(tx, write)}`, [releaseId]);
  return row;
}

// Don't filter out a competing activation, even if it is not launchable. The
// admission transaction must hold the activation and original publication locks.
export async function readActiveLaunchDeployment(tx: IDatabase, workflowId: string, write: boolean) {
  const rows = await tx.query<FollowDeployment>(`SELECT ${deploymentFields}, from_deploy_number FROM workflow_deploy_history
    WHERE workflow_id = ? AND is_active = 1 LIMIT 2${lock(tx, write)}`, [workflowId]);
  return rows.length === 1 ? rows[0] : null;
}

export async function readLaunchDeploymentByTag(tx: IDatabase, workflowId: string, tagName: string, write: boolean) {
  const rows = await tx.query<FollowDeployment>(`SELECT ${deploymentFields}, from_deploy_number FROM workflow_deploy_history
    WHERE workflow_id = ? AND action = 'deploy' AND tag_name = ? LIMIT 2${lock(tx, write)}`, [workflowId, tagName]);
  return rows.length === 1 ? rows[0] : null;
}

export type AdmissionRow = {
  launch_hash: string; request_hash: string; admission_id: string; descriptor_json: string; flow_id: string | null;
};

export async function readAdmission(tx: IDatabase, launchHash: string, forUpdate: boolean) {
  const [row] = await tx.query<AdmissionRow>(`SELECT launch_hash, request_hash, admission_id, descriptor_json, flow_id
    FROM workflow_launch_admissions WHERE launch_hash = ?${lock(tx, forUpdate)}`, [launchHash]);
  return row;
}

/** Historical admissions are exclusion evidence only, never bound-run authority.
 * The table may legitimately be absent. On MySQL read the exact key directly:
 * information_schema can hide a table the connection lacks SELECT privileges on. */
export async function hasHistoricalLaunchAdmission(tx: IDatabase, launchHash: string): Promise<boolean> {
  if (tx.dbType === 'sqlite') {
    const exists = await tx.query(`SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?`, ['workflow_launch_admissions']);
    if (!exists.length) return false;
  }
  try { return !!await readAdmission(tx, launchHash, true); }
  catch (error) {
    if (isMissingLegacyTable(tx, error, 'workflow_launch_admissions')) return false;
    throw error;
  }
}

/** A current read under the exact grant lock fences different native IDs for one
 * delivery. Retain indexed origin/workflow predicates; compare string identities
 * byte-exactly rather than relying on the database's default collation. The
 * Run's env column is a descriptive label, not an authenticated namespace. */
export async function readBoundLaunchAttempts(tx: IDatabase, originBotId: string, workflowId: string, launchKey: string) {
  const mysql = tx.dialect.driver === 'mysql2';
  const extracted = `JSON_EXTRACT(state_json, '$.workflowLaunch.launchKey')`;
  const key = `(CASE WHEN JSON_VALID(state_json) THEN ${mysql ? `JSON_UNQUOTE(${extracted})` : extracted} ELSE NULL END)`;
  const exact = (field: string) => mysql ? `BINARY ${field} = BINARY ?` : `${field} COLLATE BINARY = ?`;
  return tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs WHERE origin_bot_id = ? AND workflow_id = ?
    AND ${exact('origin_bot_id')} AND ${exact('workflow_id')} AND ${exact(key)} LIMIT 2${lock(tx, true)}`,
  [originBotId, workflowId, originBotId, workflowId, launchKey]);
}

function duplicate(error: unknown): boolean {
  const e = error as { code?: string; errno?: number } | null;
  return e?.code === 'SQLITE_CONSTRAINT_PRIMARYKEY' || e?.code === 'SQLITE_CONSTRAINT_UNIQUE'
    || e?.code === 'ER_DUP_ENTRY' || e?.errno === 1062;
}

/** A duplicate is not a successful admission. The caller must read and verify the winning receipt. */
export async function insertAdmission(tx: IDatabase, row: Omit<AdmissionRow, 'flow_id'>): Promise<'inserted' | 'duplicate'> {
  const now = tx.dialect.now();
  try {
    const result = await tx.exec(`INSERT INTO workflow_launch_admissions
      (launch_hash, request_hash, admission_id, descriptor_json, gmt_create, gmt_modified) VALUES (?, ?, ?, ?, ?, ?)`,
    [row.launch_hash, row.request_hash, row.admission_id, row.descriptor_json, now, now]);
    if (result.affectedRows !== 1) throw new Error('Launch admission not persisted');
    return 'inserted';
  } catch (error) {
    if (!duplicate(error)) throw error;
    return 'duplicate';
  }
}

type MirrorRow = {
  flow_id: string; workflow_id: string; workflow_version: number | null; workflow_deploy_number: number | null;
  status: string; state_json: string | null;
};

export async function lockLaunchMirror(tx: IDatabase, flowId: string) {
  const [row] = await tx.query<MirrorRow>(`SELECT flow_id, workflow_id, workflow_version, workflow_deploy_number,
    status, state_json FROM flow_runs WHERE flow_id = ?${lock(tx, true)}`, [flowId]);
  return row;
}

export async function bindAdmission(tx: IDatabase, row: AdmissionRow, flowId: string): Promise<boolean> {
  try {
    const result = await tx.exec(`UPDATE workflow_launch_admissions SET flow_id = ?, gmt_modified = ?
      WHERE launch_hash = ? AND request_hash = ? AND admission_id = ? AND flow_id IS NULL`,
    [flowId, tx.dialect.now(), row.launch_hash, row.request_hash, row.admission_id]);
    return result.affectedRows === 1;
  } catch (error) {
    if (!duplicate(error)) throw error;
    return false; // A different receipt already owns this flow.
  }
}
