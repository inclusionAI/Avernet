import { isDeepStrictEqual } from 'node:util';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasResultSaveFailure } from './result-save-failure-marker.js';
import { hasAuditedRetryOwner } from './legacy-retry-write-fence.js';
import { exactRecoveryColumn, hasFencedRetryGeneration, hasUniqueRecoveryAttemptKey, insertRecoveryRetryReceipt,
  type RecoveryRetryAdmission, type RecoveryRetryAuthorization, type RecoveryRetryReceiptSelector } from './run-recovery-retry-admission.js';
import { isMissingFenceColumn, resultSaveInteger, resultSaveVersion, selectKnownResultSaveGeneration,
  type ResultSaveNodeRow } from './node-result-save-block.js';
import { FENCED_RETRY_PROTOCOL } from './recovery-result-save-reservation.js';

export class RetryCheckpointInvalid extends Error {}
type State = Record<string, unknown>;
export type SavedRetryRun = {
  status: string; retry_epoch: number | null; workflow_id: string;
  state_json: string | null; params_json: string | null; completed_at: number | null;
};

function isObject(value: unknown): value is State {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function objectJson(value: unknown): State {
  if (typeof value !== 'string') throw new Error('Expected JSON object string');
  const parsed: unknown = JSON.parse(value);
  if (!isObject(parsed)) throw new Error('Expected JSON object');
  return parsed;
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

function readSavedCheckpoint(row: SavedRetryRun, previousEpoch: number) {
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
  return { current: canonical ?? embedded ?? {}, params, hasEmbedded, embeddedValue };
}

function prepareCheckpoint(row: SavedRetryRun, next: State, stateJson: string,
  { current, params, hasEmbedded, embeddedValue }: ReturnType<typeof readSavedCheckpoint>): { stateJson: string; paramsJson: string | null } {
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
  if (hasEmbedded && params) params._clawmind_state = typeof embeddedValue === 'string' ? serialized : merged;
  return { stateJson: serialized, paramsJson: hasEmbedded ? JSON.stringify(params) : row.params_json };
}

type RecoveryRetryScope = [targetNodeId: string, ...descendants: string[]];

function recoveryRetryScope(current: State, workflowId: string, targetNodeId: string): RecoveryRetryScope | undefined {
  // Historical checkpoints without a snapshot retain the selected-node check.
  // ClawMind itself requires a snapshot for a new device-backed retry.
  if (!Object.hasOwn(current, 'workflowSnapshot')) return [targetNodeId];
  const snapshot = current.workflowSnapshot;
  if (!isObject(snapshot) || snapshot.id !== workflowId || !Array.isArray(snapshot.nodes)) return;
  const graph = new Map<string, { dependencies: unknown[]; children: string[] }>();
  for (const node of snapshot.nodes) {
    if (!isObject(node) || typeof node.id !== 'string' || !node.id.trim() || graph.has(node.id) || !Array.isArray(node.dependsOn)) return;
    graph.set(node.id, { dependencies: node.dependsOn, children: [] });
  }
  if (!graph.has(targetNodeId)) return;
  for (const [nodeId, { dependencies }] of graph) {
    for (const dependency of dependencies) {
      const upstream = typeof dependency === 'string' ? graph.get(dependency) : undefined;
      if (!upstream) return;
      upstream.children.push(nodeId);
    }
  }
  // Match ClawMind's static target-and-descendants reset, regardless of node order.
  const seen = new Set([targetNodeId]);
  for (const nodeId of seen) {
    for (const child of graph.get(nodeId)?.children ?? []) seen.add(child);
  }
  seen.delete(targetNodeId);
  return [targetNodeId, ...Array.from(seen).sort()];
}

const exact = exactRecoveryColumn;

async function readRetryRun(db: IDatabase, flowId: string, lock: boolean): Promise<SavedRetryRun | undefined> {
  const [row] = await db.query<SavedRetryRun>(
    `SELECT status, retry_epoch, workflow_id, state_json, params_json, completed_at FROM flow_runs
     WHERE flow_id = ? AND ${exact(db, 'flow_id')}${lock && db.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId, flowId]);
  return row;
}

/** Lock the parent before touching its retry ledger. Call only inside a transaction. */
export function lockRetryRun(tx: IDatabase, flowId: string): Promise<SavedRetryRun | undefined> {
  return readRetryRun(tx, flowId, true);
}

/** Check every reused tuple, including higher attempts reachable after the first start.
 * Use the dispatch writer's exact identity, generation and CAS proof; do not
 * infer that unmarked rows are older just because the parent is terminal. */
async function hasAppendableNodeHistory(db: IDatabase, flowId: string, workflowId: string, nodeId: string,
  nextEpoch: number, lockRows: boolean, allowEmpty: boolean): Promise<boolean> {
  type AttemptRow = Pick<ResultSaveNodeRow, 'id' | 'workflow_id' | 'version' | 'system_context_json'> & { attempt: number | string };
  const lock = lockRows && db.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  let rows: AttemptRow[];
  try {
    rows = await db.query<AttemptRow>(`SELECT id, workflow_id, attempt, version, system_context_json FROM node_executions
      WHERE flow_id = ? AND ${exact(db, 'flow_id')} AND node_id = ? AND ${exact(db, 'node_id')} ORDER BY id${lock}`,
    [flowId, flowId, nodeId, nodeId]);
  } catch (error) {
    if (isMissingFenceColumn(db, error)) return false;
    throw error;
  }
  if (!rows.length) return allowEmpty;
  const byAttempt = new Map<number, AttemptRow[]>();
  for (const row of rows) {
    const attempt = resultSaveInteger(row.attempt);
    if (!Number.isSafeInteger(attempt) || attempt < 1 || !resultSaveVersion(row)) return false;
    const tuple = byAttempt.get(attempt) ?? [];
    tuple.push(row);
    byAttempt.set(attempt, tuple);
  }
  for (const tuple of byAttempt.values()) {
    if (!selectKnownResultSaveGeneration(tuple, workflowId, nextEpoch - 1)) return false;
  }
  return true;
}

async function canAppendRecoveryHistory(db: IDatabase, flowId: string, workflowId: string,
  scope: RecoveryRetryScope, nextEpoch: number, lockRows: boolean): Promise<boolean> {
  const [target] = scope;
  for (const nodeId of scope) {
    // The failed target needs an execution baseline. A descendant without any
    // exact rows has no historical tuple to disambiguate.
    if (!await hasAppendableNodeHistory(db, flowId, workflowId, nodeId, nextEpoch, lockRows, nodeId !== target)) return false;
  }
  return !await hasUniqueRecoveryAttemptKey(db);
}

function isFailedRecoveryGeneration(row: SavedRetryRun, nextEpoch: number): boolean {
  return row.status === 'failed' && row.completed_at != null && row.completed_at > 0 && (row.retry_epoch ?? 0) === nextEpoch - 1;
}

function recoveryNodeConditions(db: IDatabase, flowId: string, workflowId: string, nodeId: string, lock = '') {
  // Select the latest execution before testing its status; attempt numbers can reset on retry.
  const latestStatus = `(SELECT status FROM node_executions WHERE ${exact(db, 'flow_id')} AND ${exact(db, 'workflow_id')}
    AND ${exact(db, 'node_id')} ORDER BY started_at DESC, id DESC LIMIT 1${lock})`;
  return { conditions: ['parent_flow_id IS NULL', exact(db, latestStatus)], params: [flowId, workflowId, nodeId, 'failed'] };
}

/** Advisory, read-only preflight. The same history and latest-node predicates
 * must still pass in the locked writer; a GET does not reserve the generation. */
export async function hasRecoveryRetryHistoryReadiness(db: IDatabase, flowId: string,
  { epoch, nodeId }: RecoveryRetryReceiptSelector): Promise<boolean> {
  const row = await readRetryRun(db, flowId, false);
  if (!row || !isFailedRecoveryGeneration(row, epoch) || await hasAuditedRetryOwner(db, flowId, false)) return false;
  let scope: RecoveryRetryScope | undefined;
  try { scope = recoveryRetryScope(readSavedCheckpoint(row, epoch - 1).current, row.workflow_id, nodeId); }
  catch { return false; }
  if (!scope || !await canAppendRecoveryHistory(db, flowId, row.workflow_id, scope, epoch, false)) return false;
  const gate = recoveryNodeConditions(db, flowId, row.workflow_id, nodeId);
  const rows = await db.query(`SELECT 1 FROM flow_runs WHERE flow_id = ? AND ${exact(db, 'flow_id')}
    AND ${exact(db, 'workflow_id')} AND ${exact(db, 'status')} AND COALESCE(retry_epoch, 0) = ? AND completed_at > 0
    AND ${gate.conditions.join(' AND ')} LIMIT 1`, [flowId, flowId, row.workflow_id, 'failed', epoch - 1, ...gate.params]);
  return rows.length === 1;
}

type CheckpointUpdateOutcome = 'resumed' | 'conflict' | 'not_admitted';
type ResumeOutcome = 'resumed' | 'not_found' | 'conflict';
export type RecoveryRetryResumeOutcome = ResumeOutcome | 'not_admitted';

/** Update a locked run and its checkpoint, without treating a same-epoch write as a replay. */
export async function updateRetryCheckpoint(tx: IDatabase, flowId: string, row: SavedRetryRun,
  nextEpoch: number, stateJson: string): Promise<boolean> {
  const next = validateRetryCheckpoint(stateJson, nextEpoch);
  return await writeRetryCheckpoint(tx, flowId, row, nextEpoch, stateJson, next) === 'resumed';
}

async function writeRetryCheckpoint(tx: IDatabase, flowId: string, row: SavedRetryRun, nextEpoch: number,
  stateJson: string, next: State, recovery?: RecoveryRetryAdmission, authorize?: RecoveryRetryAuthorization): Promise<CheckpointUpdateOutcome> {
  if (next.workflowId !== undefined && next.workflowId !== row.workflow_id) {
    throw new RetryCheckpointInvalid('state_json checkpoint workflow identity does not match the run');
  }
  if (['cancelled', 'canceled'].includes(row.status.trim().toLowerCase()) || (row.retry_epoch ?? 0) !== nextEpoch - 1) return 'conflict';
  if (await hasResultSaveFailure(tx, flowId)) return 'conflict';
  if (recovery && (!authorize || !isFailedRecoveryGeneration(row, nextEpoch))) return 'conflict';
  let checkpoint: ReturnType<typeof prepareCheckpoint>;
  let scope: RecoveryRetryScope | undefined;
  try {
    const saved = readSavedCheckpoint(row, nextEpoch - 1);
    if (recovery) {
      scope = recoveryRetryScope(saved.current, row.workflow_id, recovery.nodeId);
      if (!scope || !isDeepStrictEqual(saved.current.workflowSnapshot, next.workflowSnapshot)) return 'conflict';
    }
    checkpoint = prepareCheckpoint(row, next, stateJson, saved);
  } catch { return 'conflict'; }
  if (scope && !await canAppendRecoveryHistory(tx, flowId, row.workflow_id, scope, nextEpoch, true)) return 'conflict';
  const conditions = ['flow_id = ?', exact(tx, 'flow_id'), 'COALESCE(retry_epoch, 0) = ?'];
  const params: unknown[] = [flowId, flowId, nextEpoch - 1];
  for (const [column, value] of Object.entries(row) as [keyof SavedRetryRun, SavedRetryRun[keyof SavedRetryRun]][]) {
    if (value === null) conditions.push(`${column} IS NULL`);
    else { conditions.push(typeof value === 'string' ? exact(tx, column) : `${column} = ?`); params.push(value); }
  }
  if (recovery) {
    const { nodeId, requestId } = recovery;
    const grant = await authorize?.(tx, { flowId, epoch: nextEpoch, nodeId, requestId });
    const lock = grant === false && tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
    const gate = recoveryNodeConditions(tx, flowId, row.workflow_id, nodeId, lock);
    conditions.push(...gate.conditions);
    params.push(...gate.params);
    if (grant === false) {
      // A policy denial is definitive only while the exact CAS predicates still hold
      // and there is no admission receipt. Recheck without attempting any writes.
      const eligible = await tx.query(`SELECT 1 FROM flow_runs WHERE ${conditions.join(' AND ')} LIMIT 1${lock}`, params);
      return eligible.length === 1 && !await hasFencedRetryGeneration(tx, flowId, nextEpoch) ? 'not_admitted' : 'conflict';
    }
    if (grant !== true) return 'conflict';
  }
  const result = await tx.exec(
    `UPDATE flow_runs SET status = 'running', retry_epoch = ?, state_json = ?, params_json = ?, completed_at = NULL, gmt_modified = ?
     WHERE ${conditions.join(' AND ')}`, [nextEpoch, checkpoint.stateJson, checkpoint.paramsJson, tx.dialect.now(), ...params]);
  if (!Number.isSafeInteger(result.affectedRows) || result.affectedRows < 0 || result.affectedRows > 1) throw new Error('Invalid retry checkpoint affectedRows');
  return result.affectedRows === 1 ? 'resumed' : 'conflict';
}

/** Compatibility path for engines that do not send state_json. Never edit a checkpoint here. */
export async function resumeWithoutCheckpoint(db: IDatabase, flowId: string, nextEpoch: number): Promise<ResumeOutcome> {
  return db.transaction(async tx => {
    const [row] = await tx.query<{ flow_id: string; status: string; retry_epoch: number | null }>(`SELECT flow_id, status, retry_epoch
      FROM flow_runs WHERE flow_id = ?${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId]);
    if (!row) return 'not_found';
    if (await hasResultSaveFailure(tx, row.flow_id) || await hasAuditedRetryOwner(tx, row.flow_id)) return 'conflict';
    // Replay may not borrow a generation already admitted by batch recovery. Use the stored ID.
    if (row.status === 'running' && row.retry_epoch === nextEpoch) {
      return await hasFencedRetryGeneration(tx, row.flow_id, nextEpoch) ? 'conflict' : 'resumed';
    }
    if ((row.retry_epoch ?? 0) !== nextEpoch - 1) return 'conflict';
    const result = await tx.exec(`UPDATE flow_runs SET status = 'running', retry_epoch = ?, completed_at = NULL, gmt_modified = ?
      WHERE flow_id = ? AND LOWER(TRIM(status)) NOT IN ('cancelled', 'canceled') AND COALESCE(retry_epoch, 0) = ?`,
    [nextEpoch, tx.dialect.now(), row.flow_id, nextEpoch - 1]);
    return result.affectedRows > 0 ? 'resumed' : 'conflict';
  });
}

/** Legacy v1 or the receipt-backed recovery path. Neither may reopen a v2-owned run. */
export function resumeWithCheckpoint(db: IDatabase, flowId: string, nextEpoch: number, stateJson: string): Promise<ResumeOutcome>;
export function resumeWithCheckpoint(db: IDatabase, flowId: string, nextEpoch: number, stateJson: string,
  recovery: RecoveryRetryAdmission, authorize: RecoveryRetryAuthorization): Promise<RecoveryRetryResumeOutcome>;
export async function resumeWithCheckpoint(
  db: IDatabase, flowId: string, nextEpoch: number, stateJson: string, recovery?: RecoveryRetryAdmission,
  authorize?: RecoveryRetryAuthorization,
): Promise<RecoveryRetryResumeOutcome> {
  const next = validateRetryCheckpoint(stateJson, nextEpoch);
  if (recovery && (!Object.hasOwn(next, 'recoveryRetryRequestId') || next.recoveryRetryRequestId !== recovery.requestId
    || !Object.hasOwn(next, 'recoveryRetryProtocol') || next.recoveryRetryProtocol !== FENCED_RETRY_PROTOCOL)) {
    throw new RetryCheckpointInvalid('state_json checkpoint must match the fenced retry request and protocol');
  }
  // A rolled-back engine may replay a locally persisted fenced intent through the legacy route.
  // Do not admit or acknowledge it through the legacy route.
  if (!recovery && next.recoveryRetryProtocol === FENCED_RETRY_PROTOCOL) return 'conflict';
  return db.transaction(async tx => {
    const row = await lockRetryRun(tx, flowId);
    if (!row) return 'not_found';
    if (next.workflowId !== undefined && next.workflowId !== row.workflow_id) {
      throw new RetryCheckpointInvalid('state_json checkpoint workflow identity does not match the run');
    }
    if (['cancelled', 'canceled'].includes(row.status.trim().toLowerCase())
      || ['_fanoutIdentity', '_fanoutRevision'].some(key => Object.hasOwn(next, key))) return 'conflict';
    if (await hasResultSaveFailure(tx, flowId) || await hasAuditedRetryOwner(tx, flowId)) return 'conflict';
    if (row.status === 'running' && row.retry_epoch === nextEpoch && row.completed_at === null) {
      // Fenced PUTs only admit a new generation. Reconcile through exact receipt readback.
      // Keep legacy replay only for generations that are not fenced.
      return recovery || await hasFencedRetryGeneration(tx, flowId, nextEpoch) ? 'conflict' : 'resumed';
    }
    const outcome = await writeRetryCheckpoint(tx, flowId, row, nextEpoch, stateJson, next, recovery, authorize);
    if (outcome !== 'resumed') return outcome;
    if (recovery) await insertRecoveryRetryReceipt(tx, { flowId, workflowId: row.workflow_id }, nextEpoch, recovery);
    return 'resumed';
  });
}
