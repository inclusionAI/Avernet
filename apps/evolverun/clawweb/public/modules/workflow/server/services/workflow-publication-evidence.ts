import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import type { BoundWorkflowRelease } from '../contracts/workflow-launch.js';
import { isMissingLegacyTable } from '../repositories/legacy-retry-write-fence.js';
import type { WorkflowDeployHistoryRow } from '../repositories/workflow-deploy-history-repository.js';

type Publication = Omit<BoundWorkflowRelease, 'releaseId' | 'commit'>;
type History = Pick<WorkflowDeployHistoryRow, 'workflow_id' | 'pack_id' | 'deploy_number' | 'version' | 'action'
  | 'tag_name' | 'from_deploy_number' | 'spec_json' | 'bot_id' | 'owner_id'> & { release_id: string };

/** A deployment tag is allocated per workflow, not per Pack or spec version.
 * Read the physical ID as text: insertId may already have lost BIGINT precision. */
export async function publicationHistory(tx: IDatabase, release: Publication): Promise<History | null> {
  const rows = await tx.query<History>(`SELECT CAST(id AS CHAR) AS release_id, workflow_id, pack_id, deploy_number,
    version, action, tag_name, from_deploy_number, spec_json, bot_id, owner_id FROM workflow_deploy_history
    WHERE workflow_id = ? AND deploy_number = ? AND action = 'deploy' LIMIT 2`, [release.workflowId, release.deployNumber]);
  const row = rows[0];
  if (rows.length !== 1 || !isRolloutDecimalId(row.release_id) || row.workflow_id !== release.workflowId
    || row.action !== 'deploy' || row.from_deploy_number !== null || row.pack_id !== release.packId
    || row.deploy_number !== release.deployNumber || row.version !== release.version
    || row.tag_name !== release.tagName || row.spec_json !== release.specJson) return null;
  return row;
}

const sha256 = (text: string) => createHash('sha256').update(text, 'utf8').digest('hex');
const publicationId = (releaseId: string) => sha256(`clawweb-pack-publication/v1:${releaseId}`);

/** Deliberate allowlist: never serialize a PreparedDeployment (contains a Git bundle),
 * the workflow document, or user-controlled deployment notes into this record. */
export function publicationRecord(release: BoundWorkflowRelease) {
  const { releaseId, workflowId, packId, deployNumber, version, tagName, specJson, commit } = release;
  const id = publicationId(releaseId);
  const body = JSON.stringify({ schemaVersion: 'clawweb-pack-publication/v1', status: 'succeeded',
    releaseId, workflowId, packId, deployNumber, version, tagName, specHash: sha256(specJson), commit });
  return { record_id: id, workflow_id: workflowId, task_id: id, revision: version, record_kind: 'pack_publication',
    state_version: 0, request_key: id, request_digest: sha256(body), body_json: body };
}

export async function publicationRecords(tx: IDatabase, releaseId: string) {
  const id = publicationId(releaseId);
  try {
    return await tx.query<ReturnType<typeof publicationRecord>>(`SELECT record_id, workflow_id, task_id, revision,
      record_kind, state_version, request_key, request_digest, body_json FROM workflow_repair_release_records
      WHERE record_id = ? OR request_key = ? OR (task_id = ? AND record_kind = 'pack_publication') LIMIT 2`, [id, id, id]);
  } catch (error) {
    // Old installs without v142 can still deploy, but cannot attest new launches.
    if (isMissingLegacyTable(tx, error, 'workflow_repair_release_records')) return null;
    throw error;
  }
}

/** Only called after the verified Git push, inside the history activation transaction. */
export async function recordWorkflowPublication(tx: IDatabase, release: Omit<BoundWorkflowRelease, 'releaseId'>) {
  const history = await publicationHistory(tx, release);
  if (!history) throw new Error('Published workflow history mismatch');
  const existing = await publicationRecords(tx, history.release_id);
  if (existing === null) return;
  if (existing.length) throw new Error('Workflow publication already recorded');
  const record = publicationRecord({ ...release, releaseId: history.release_id });
  const now = Date.now();
  const inserted = await tx.exec(`INSERT INTO workflow_repair_release_records
    (record_id, workflow_id, task_id, revision, record_kind, state_version, request_key, request_digest,
      body_json, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  [record.record_id, record.workflow_id, record.task_id, record.revision, record.record_kind, record.state_version,
    record.request_key, record.request_digest, record.body_json, now, now]);
  if (inserted.affectedRows !== 1) throw new Error('Workflow publication receipt write failed');
}
