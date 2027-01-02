import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { unchangedWorkflowLaunch } from '../contracts/workflow-launch.js';
import { approvalReadyFlowSql } from './approval-ready-sql.js';
import { syncReadyForFlow } from './approval-ready-write.js';
import { hasResultSaveFailure, isResultSaveFailureMarked } from './result-save-failure-marker.js';
import { hasAuditedRetryOwner, isMissingLegacyTable } from './legacy-retry-write-fence.js';
import { hasOpenWebRetry, hasWebRetryPrefix, readWebRetryAdmission, validWebRetryRequestId, webRetryFreshSql, type WebRetryClaim } from './run-id-retry-mailbox.js';
import { exactRecoveryColumn, findRecoveryRetryReceipt, hasFencedRetryGeneration, insertRecoveryRetryReceipt,
  type RecoveryRetryAdmission } from './run-recovery-retry-admission.js';

export class RetryCheckpointInvalid extends Error {}
class SavedCheckpointConflict extends Error {}
type State = Record<string, unknown>;
export type SavedRetryRun = {
  status: string; retry_epoch: number | null; workflow_id: string;
  state_json: string | null; params_json: string | null; completed_at: number | null;
};
type LockedRetryRun = SavedRetryRun & { was_ready: number | string };

function objectJson(value: unknown): State {
  if (typeof value !== 'string') throw new Error('Expected JSON object string');
  const parsed: unknown = JSON.parse(value);
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Expected JSON object');
  return parsed as State;
}

/** Present-but-invalid aliases must never fall back to a valid sibling. */
function checkpointEpoch(state: State): number {
  const aliases = ['retryEpoch', 'recoveryEpoch'].filter(key => Object.hasOwn(state, key));
  if (!aliases.length) return 0;
  const epoch = state[aliases[0]];
  if (!Number.isSafeInteger(epoch) || (epoch as number) < 0 || aliases.some(key => state[key] !== epoch)) {
    throw new Error('Invalid checkpoint epoch aliases');
  }
  return epoch as number;
}
/** Invalid caller data must fail before any admission write (including replay). */
export function validateRetryCheckpoint(stateJson: unknown, nextEpoch: number): State {
  let state: State;
  try { state = objectJson(stateJson); }
  catch { throw new RetryCheckpointInvalid('state_json must be a valid checkpoint JSON object string'); }
  try { if (checkpointEpoch(state) !== nextEpoch) throw new Error('Mismatched epoch'); }
  catch { throw new RetryCheckpointInvalid('state_json checkpoint retryEpoch/recoveryEpoch must match retry_epoch'); }
  return state;
}

function prepareCheckpoint(row: SavedRetryRun, next: State, stateJson: string, previousEpoch: number): { stateJson: string; paramsJson: string | null } {
  try {
    const params = row.params_json === null ? null : objectJson(row.params_json);
    const hasEmbedded = params !== null && Object.hasOwn(params, '_clawmind_state');
    const embeddedValue = hasEmbedded ? params._clawmind_state : undefined;
    const embedded = hasEmbedded ? (typeof embeddedValue === 'string' ? objectJson(embeddedValue)
      : objectJson(JSON.stringify(embeddedValue))) : undefined;
    const canonical = row.state_json === null ? undefined : objectJson(row.state_json);
    for (const prior of [canonical, embedded]) {
      if (!prior) continue;
      if (checkpointEpoch(prior) !== previousEpoch
        || (prior.workflowId !== undefined && prior.workflowId !== row.workflow_id)) throw new Error('Saved identity or epoch mismatch');
    }
    if (canonical && embedded && !isDeepStrictEqual(canonical, embedded)) throw new Error('Saved checkpoint disagreement');
    const current = canonical ?? embedded ?? {};
    if (!unchangedWorkflowLaunch(current, next)) throw new Error('Workflow launch identity is immutable');
    if ([next, current].some(state => ['_fanoutIdentity', '_fanoutRevision'].some(key => Object.hasOwn(state, key)))) {
      throw new Error('Managed child checkpoints require revision CAS');
    }
    // Preserve existing fanout authority exactly; retry admission cannot author it.
    const { subworkflowFanouts: _untrusted, ...merged } = next;
    if (Object.hasOwn(current, 'fanoutOrigin')) {
      if (Object.hasOwn(next, 'fanoutOrigin') && !isDeepStrictEqual(current.fanoutOrigin, next.fanoutOrigin)) throw new Error('Fanout origin is immutable');
      merged.fanoutOrigin = current.fanoutOrigin;
    }
    if (Object.hasOwn(current, 'subworkflowFanouts')) merged.subworkflowFanouts = current.subworkflowFanouts;
    const serialized = isDeepStrictEqual(merged, next) ? stateJson : JSON.stringify(merged);
    if (hasEmbedded) params._clawmind_state = typeof embeddedValue === 'string' ? serialized : merged;
    return { stateJson: serialized, paramsJson: hasEmbedded ? JSON.stringify(params) : row.params_json };
  } catch { throw new SavedCheckpointConflict('Saved retry checkpoint conflicts with the original attempt'); }
}

const exact = exactRecoveryColumn;

/** Lock the parent before touching its retry ledger. Call only inside a transaction. */
export async function lockRetryRun(tx: IDatabase, flowId: string): Promise<LockedRetryRun | undefined> {
  const [row] = await tx.query<LockedRetryRun>(
    `SELECT status, retry_epoch, workflow_id, state_json, params_json, completed_at, ${approvalReadyFlowSql('flow_runs')} AS was_ready FROM flow_runs
     WHERE flow_id = ? AND ${exact(tx, 'flow_id')}${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId, flowId]);
  return row;
}

/** Update a locked run and its checkpoint, without treating a same-epoch write as a replay. */
export async function updateRetryCheckpoint(tx: IDatabase, flowId: string, row: LockedRetryRun,
  nextEpoch: number, stateJson: string, recovery?: RecoveryRetryAdmission, webRequestRowId?: number): Promise<boolean> {
  const next = validateRetryCheckpoint(stateJson, nextEpoch);
  if (next.workflowId !== undefined && next.workflowId !== row.workflow_id) {
    throw new RetryCheckpointInvalid('state_json checkpoint workflow identity does not match the run');
  }
  if (['cancelled', 'canceled'].includes(row.status.trim().toLowerCase()) || (row.retry_epoch ?? 0) !== nextEpoch - 1) return false;
  if (await hasResultSaveFailure(tx, flowId)) return false;
  if (recovery && (row.status !== 'failed' || row.completed_at == null || row.completed_at <= 0)) return false;
  let checkpoint: { stateJson: string; paramsJson: string | null };
  try { checkpoint = prepareCheckpoint(row, next, stateJson, nextEpoch - 1); }
  catch (error) { if (error instanceof SavedCheckpointConflict) return false; throw error; }
  const conditions = ['flow_id = ?', exact(tx, 'flow_id'), 'COALESCE(retry_epoch, 0) = ?'];
  const params: unknown[] = [flowId, flowId, nextEpoch - 1];
  // The computed eligibility flag is not a stored column in the CAS snapshot.
  const { was_ready, ...snapshot } = row;
  for (const [column, value] of Object.entries(snapshot)) {
    if (value === null) conditions.push(`${column} IS NULL`);
    else { conditions.push(typeof value === 'string' ? exact(tx, column) : `${column} = ?`); params.push(value); }
  }
  if (recovery) {
    conditions.push('parent_flow_id IS NULL');
    // Select the latest execution before testing its status; attempt numbers can reset on retry.
    const latestStatus = `(SELECT status FROM node_executions WHERE ${exact(tx, 'flow_id')} AND ${exact(tx, 'workflow_id')}
      AND ${exact(tx, 'node_id')} ORDER BY started_at DESC, id DESC LIMIT 1)`;
    conditions.push(exact(tx, latestStatus));
    params.push(flowId, row.workflow_id, recovery.nodeId, 'failed');
  }
  if (webRequestRowId !== undefined) {
    conditions.push(`EXISTS (SELECT 1 FROM flow_retry_requests WHERE id = ? AND status = 'web_claimed' AND ${webRetryFreshSql(tx)})`);
    params.push(webRequestRowId);
  }
  const result = await tx.exec(
    `UPDATE flow_runs SET status = 'running', retry_epoch = ?, state_json = ?, params_json = ?, completed_at = NULL, gmt_modified = ?
     WHERE ${conditions.join(' AND ')}`, [nextEpoch, checkpoint.stateJson, checkpoint.paramsJson, tx.dialect.now(), ...params]);
  if (!Number.isSafeInteger(result.affectedRows) || result.affectedRows < 0 || result.affectedRows > 1) throw new Error('Invalid retry checkpoint affectedRows');
  if (result.affectedRows === 1 && Number(was_ready) === 0) await syncReadyForFlow(tx, flowId);
  return result.affectedRows === 1;
}

type ResumeOutcome = 'resumed' | 'not_found' | 'conflict';

async function legacyResumeBlockedByWeb(tx: IDatabase, flowId: string): Promise<boolean> {
  try { return await hasOpenWebRetry(tx, flowId); }
  catch (error) {
    // Older checkpoint-compatible schemas could not have persisted a Web request.
    if (isMissingLegacyTable(tx, error, 'flow_retry_requests')) return false;
    throw error;
  }
}

/** Compatibility path for engines that do not send state_json. Never edit a checkpoint here. */
export async function resumeWithoutCheckpoint(db: IDatabase, flowId: string, nextEpoch: number): Promise<ResumeOutcome> {
  // Fast path: a run already carrying the terminal result-save-failure marker can never be
  // resumed, so refuse before opening the parent-locked transaction and avoid contending on
  // the flow_runs row lock when concurrent retries pile up on the same stuck run. A negative
  // read is not authoritative; the in-transaction hasResultSaveFailure re-checks under the lock.
  if (await isResultSaveFailureMarked(db, flowId)) return 'conflict';
  return db.transaction(async tx => {
    const [row] = await tx.query<{ flow_id: string; status: string; retry_epoch: number | null; was_ready: number | string }>(
      `SELECT flow_id, status, retry_epoch, ${approvalReadyFlowSql('flow_runs')} AS was_ready
      FROM flow_runs WHERE flow_id = ?${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId]);
    if (!row) return 'not_found';
    if (await hasResultSaveFailure(tx, row.flow_id) || await hasAuditedRetryOwner(tx, row.flow_id)) return 'conflict';
    // Replay may not borrow a generation already admitted by batch recovery. Use the stored ID.
    if (row.status === 'running' && row.retry_epoch === nextEpoch) {
      return await hasFencedRetryGeneration(tx, row.flow_id, nextEpoch) ? 'conflict' : 'resumed';
    }
    if ((row.retry_epoch ?? 0) !== nextEpoch - 1 || await legacyResumeBlockedByWeb(tx, row.flow_id)) return 'conflict';
    const result = await tx.exec(`UPDATE flow_runs SET status = 'running', retry_epoch = ?, completed_at = NULL, gmt_modified = ?
      WHERE flow_id = ? AND LOWER(TRIM(status)) NOT IN ('cancelled', 'canceled') AND COALESCE(retry_epoch, 0) = ?`,
    [nextEpoch, tx.dialect.now(), row.flow_id, nextEpoch - 1]);
    if (result.affectedRows > 0 && Number(row.was_ready) === 0) await syncReadyForFlow(tx, row.flow_id);
    return result.affectedRows > 0 ? 'resumed' : 'conflict';
  });
}

/** Retry admission from legacy v1, batch recovery, or the dedicated Web route. */
export function resumeWithCheckpoint(
  db: IDatabase, flowId: string, nextEpoch: number, stateJson: string, recovery?: RecoveryRetryAdmission,
): Promise<ResumeOutcome>;
export function resumeWithCheckpoint(
  db: IDatabase, flowId: string, nextEpoch: number, stateJson: string, recovery: undefined, web: WebRetryClaim,
): Promise<ResumeOutcome | 'web_retry_conflict'>;
export async function resumeWithCheckpoint(
  db: IDatabase, flowId: string, nextEpoch: number, stateJson: string, recovery?: RecoveryRetryAdmission, web?: WebRetryClaim,
): Promise<ResumeOutcome | 'web_retry_conflict'> {
  const next = validateRetryCheckpoint(stateJson, nextEpoch);
  if (web) {
    if (recovery || !validWebRetryRequestId(web.requestId) || next.recoveryRetryRequestId !== web.requestId) return 'conflict';
  } else if (hasWebRetryPrefix(next.recoveryRetryRequestId) || hasWebRetryPrefix(recovery?.requestId)) {
    return 'conflict';
  }
  // Fast path: a run already carrying the terminal result-save-failure marker can never be
  // resumed, so refuse before opening the parent-locked transaction and avoid contending on
  // the flow_runs row lock when concurrent retries pile up on the same stuck run. Skip this
  // for Web retry admission, whose replay/claim semantics still need the locked path, and
  // skip it when the supplied checkpoint pins a workflow identity: the locked path validates
  // that identity (throwing RetryCheckpointInvalid on mismatch) before the marker check, so a
  // pre-transaction short-circuit here would turn that hard error into a plain 'conflict' and
  // reorder the two checks. A negative read is not authoritative; the in-transaction
  // hasResultSaveFailure re-checks under the parent lock.
  if (!web && next.workflowId === undefined && await isResultSaveFailureMarked(db, flowId)) return 'conflict';
  return db.transaction(async tx => {
    const row = await lockRetryRun(tx, flowId);
    if (!row) return 'not_found';
    if (web) {
      const admission = await readWebRetryAdmission(tx, flowId, web, nextEpoch, next);
      if (!admission) return 'conflict';
      if (admission.kind === 'replay') return 'resumed';
      if (admission.kind === 'not_admitted') return 'web_retry_conflict';
      const correlated = { requestId: web.requestId, nodeId: admission.nodeId };
      if (!await updateRetryCheckpoint(tx, flowId, row, nextEpoch, stateJson, correlated, admission.rowId)) return 'web_retry_conflict';
      await insertRecoveryRetryReceipt(tx, { flowId, workflowId: row.workflow_id }, nextEpoch, correlated);
      return 'resumed';
    }
    if (next.workflowId !== undefined && next.workflowId !== row.workflow_id) {
      throw new RetryCheckpointInvalid('state_json checkpoint workflow identity does not match the run');
    }
    if (['cancelled', 'canceled'].includes(row.status.trim().toLowerCase())
      || ['_fanoutIdentity', '_fanoutRevision'].some(key => Object.hasOwn(next, key))) return 'conflict';
    if (await hasResultSaveFailure(tx, flowId) || await hasAuditedRetryOwner(tx, flowId)) return 'conflict';
    const identity = { flowId, workflowId: row.workflow_id };
    // A replay never rewrites a checkpoint already in progress.
    if (row.status === 'running' && row.retry_epoch === nextEpoch && row.completed_at === null) {
      const replay = recovery ? await findRecoveryRetryReceipt(tx, identity, nextEpoch, recovery)
        : !await hasFencedRetryGeneration(tx, flowId, nextEpoch);
      return replay ? 'resumed' : 'conflict';
    }
    if (await legacyResumeBlockedByWeb(tx, flowId)) return 'conflict';
    if (!await updateRetryCheckpoint(tx, flowId, row, nextEpoch, stateJson, recovery)) return 'conflict';
    if (recovery) await insertRecoveryRetryReceipt(tx, identity, nextEpoch, recovery);
    return 'resumed';
  });
}
