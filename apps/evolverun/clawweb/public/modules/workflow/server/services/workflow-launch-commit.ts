import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { isRolloutDecimalId } from '../contracts/workflow-instance-rollout.js';
import type { BoundWorkflowRelease } from '../contracts/workflow-launch.js';
import { isMissingLegacyTable } from '../repositories/legacy-retry-write-fence.js';
import { assertLosslessJson } from './lossless-json-validation.js';
import { validPackGitId } from './pack-git-prepared.js';
import { publicationHistory, publicationRecord, publicationRecords } from './workflow-publication-evidence.js';

type Release = Omit<BoundWorkflowRelease, 'commit'>;
type JsonObject = Record<string, unknown>;
type LegacyReceipt = {
  workflow_id: string; request_id: string; actor_id: string; kind: string; phase: string;
  lock_workflow_id: number | null; no_error: number; result_json: string;
};

const positive = (value: number) => Number.isSafeInteger(value) && value > 0;
const oid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{40}$/.test(value) && !/^0+$/.test(value);
const object = (value: unknown): value is JsonObject => !!value && typeof value === 'object' && !Array.isArray(value);

function document(json: string): JsonObject | null {
  if (typeof json !== 'string') return null;
  try {
    assertLosslessJson(json);
    const value: unknown = JSON.parse(json);
    return object(value) ? value : null;
  } catch { return null; }
}

// The journal serialized the baseline with JSON.stringify, including unrelated
// historical BIGINTs read as JS numbers. Require the exact serialization (no
// duplicate keys) and check only the original workflow's safe row ID below.
function baselineWorkflow(json: string): unknown {
  try {
    const baseline: unknown = JSON.parse(json);
    return object(baseline) && JSON.stringify(baseline) === json ? baseline.workflow : null;
  } catch { return null; }
}

function sameDeployment(value: JsonObject, release: Release) {
  return value.workflowId === release.workflowId && value.packId === release.packId
    && value.deployNumber === release.deployNumber && value.version === release.version && value.tagName === release.tagName
    && (value.releaseId === undefined || value.releaseId === release.releaseId);
}

/** Retired v149 has no history PK in the result. Only the unique deployment
 * inserted with the completed receipt and its exact prepared snapshot qualify.
 * Never scan historical Git bundles to find a candidate. */
async function legacyReceipts(tx: IDatabase, workflowId: string): Promise<LegacyReceipt[]> {
  try {
    return await tx.query<LegacyReceipt>(`SELECT workflow_id, request_id, actor_id, kind, phase, lock_workflow_id,
      error_json IS NULL AS no_error, result_json FROM clawweb_pack_operations
      WHERE workflow_id = ? AND kind = 'deploy' AND phase = 'completed'`, [workflowId]);
  } catch (error) {
    if (isMissingLegacyTable(tx, error, 'clawweb_pack_operations')) return [];
    throw error;
  }
}

async function matchesPreparedRelease(tx: IDatabase, requestId: string, receipt: JsonObject, release: Release, spec: JsonObject) {
  // Only load the selected immutable operation, within the lossless JSON reader's
  // budget. The current workflow row contributes identity only, never its draft.
  const rows = await tx.query<{
    request_id: string; workflow_id: string; workflow_row_id: string; baseline_json: string; payload_json: string;
  }>(`SELECT op.request_id, w.workflow_id, CAST(w.id AS CHAR) AS workflow_row_id,
      CASE WHEN LENGTH(op.baseline_json) <= 8388608 THEN op.baseline_json END AS baseline_json,
      CASE WHEN LENGTH(op.payload_json) <= 8388608 THEN op.payload_json END AS payload_json
    FROM clawweb_pack_operations op JOIN workflow_specs w ON w.workflow_id = op.workflow_id
    WHERE op.request_id = ? AND op.workflow_id = ? AND op.kind = 'deploy' AND op.phase = 'completed' LIMIT 2`,
  [requestId, release.workflowId]);
  const row = rows[0];
  if (rows.length !== 1 || row.request_id !== requestId || row.workflow_id !== release.workflowId) return false;
  const workflow = baselineWorkflow(row.baseline_json);
  const payload = document(row.payload_json);
  const git = payload?.git;
  return object(workflow) && workflow.workflow_id === release.workflowId && Number.isSafeInteger(workflow.id)
    && String(workflow.id) === row.workflow_row_id && isRolloutDecimalId(row.workflow_row_id)
    && payload?.packId === release.packId && payload.version === release.version && payload.specJson === release.specJson
    && object(git) && sameDeployment(git, release) && git.branch === `wf/${release.workflowId}`
    && typeof spec.content === 'string' && git.content === spec.content && oid(git.tagObject)
    && git.candidateCommit === receipt.candidateCommit && git.commit === receipt.commit && git.releaseCommit === receipt.commit;
}

/** Resolve the selected stable or rolling release in the caller's transaction.
 * This is a provenance read, not a choice of release, authorization or recovery. */
export async function resolveWorkflowLaunchCommit(
  tx: IDatabase, release: Omit<BoundWorkflowRelease, 'commit'>,
): Promise<string | null> {
  const target = { ...release };
  const { releaseId, workflowId, packId, deployNumber, version, tagName, specJson } = target;
  if (!isRolloutDecimalId(releaseId) || !validPackGitId(workflowId) || /^__.+__$/.test(workflowId)
    || !validPackGitId(packId) || !positive(deployNumber) || !positive(version)
    || tagName !== `deploy/${workflowId}/#${deployNumber}`) return null;
  const spec = document(specJson);
  if (spec?.id !== workflowId || specJson.includes('\uFFFD') || (spec.packId !== undefined && spec.packId !== packId)) return null;
  const history = await publicationHistory(tx, target);
  if (history?.release_id !== releaseId) return null;

  let commit: string | null = null;
  const records = await publicationRecords(tx, releaseId);
  if (records?.length) {
    const row = records[0];
    const published = document(row.body_json)?.commit;
    if (records.length !== 1 || !oid(published)) return null;
    // Compare the entire versioned envelope, including the hash of the raw spec.
    const expected = publicationRecord({ ...target, commit: published });
    if (!isDeepStrictEqual({ ...row }, expected)) return null;
    commit = published;
  }

  for (const row of await legacyReceipts(tx, workflowId)) {
    if (row.workflow_id !== workflowId || row.kind !== 'deploy' || row.phase !== 'completed') continue;
    const result = document(row.result_json);
    if (!result) return null;
    if (result.deployNumber !== deployNumber && result.tagName !== tagName) continue;
    // Even a second identical success is ambiguous. Never select the latest row.
    if (commit !== null || row.lock_workflow_id !== null || row.no_error !== 1
      || typeof row.actor_id !== 'string' || !row.actor_id.trim() || row.actor_id !== history.owner_id || row.actor_id !== history.bot_id
      || typeof row.request_id !== 'string' || !row.request_id.trim()
      || result.requestId !== row.request_id || result.ok !== true || result.deployed !== true
      || !sameDeployment(result, target) || !oid(result.commit) || !oid(result.candidateCommit)
      || !await matchesPreparedRelease(tx, row.request_id, result, target, spec)) return null;
    // The original journaled publisher created a distinct child of candidateCommit.
    commit = result.commit;
  }
  return commit;
}
