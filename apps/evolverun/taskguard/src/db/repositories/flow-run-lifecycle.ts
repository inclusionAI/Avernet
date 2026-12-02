import type { ExecResult, IDatabase } from '../types.js';
import { nowForDb } from '../types.js';
import { expectedRetryEpoch } from './retry-epoch.js';
import { prepareRetryCheckpoint, validateRetryCheckpoint } from './retry-checkpoint.js';

export type RetryResumeOutcome = 'resumed' | 'not_found' | 'conflict';
const live = "status IN ('running', 'waiting', 'blocked', 'pending') AND completed_at IS NULL";
/** Status mirrors cannot settle a run or reopen any terminal attempt, including epoch zero. */
export async function mirrorRunStatus(db: IDatabase, flowId: string, status: string, retryEpoch?: number): Promise<boolean> {
  const epoch = expectedRetryEpoch(retryEpoch);
  if (!['running', 'waiting', 'blocked', 'pending'].includes(status)) return false;
  const result = await updateLegacyRun(db, flowId, 'status = ?, gmt_modified = ?',
    [status, nowForDb(db.dbType)], `retry_epoch = ? AND ${live}`, [epoch],
  );
  return (result?.affectedRows ?? 0) > 0;
}

export async function mirrorRunPhase(db: IDatabase, flowId: string, phase: string, retryEpoch?: number): Promise<boolean> {
  const epoch = expectedRetryEpoch(retryEpoch);
  const result = await updateLegacyRun(db, flowId, 'current_phase = ?, gmt_modified = ?',
    [phase, nowForDb(db.dbType)], `retry_epoch = ? AND ${live}`, [epoch],
  );
  return (result?.affectedRows ?? 0) > 0;
}

export function exactFlowIdSql(tx: IDatabase, column: 'flow_id' | 'parent.flow_id' = 'flow_id'): string {
  return tx.dbType === 'mysql' ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
}

/** The caller has attempted to lock the parent as Web v2 registration does. */
export async function hasAuditedRetryOwner(tx: IDatabase, flowId: string, rowLock: string, { exact = false } = {}): Promise<boolean> {
  try {
    // Keep the indexed lookup as well as the exact identity comparison.
    const predicate = exact ? ` AND ${exactFlowIdSql(tx)}` : '';
    const rows = await tx.query(`SELECT 1 FROM flow_retry_requests WHERE flow_id = ? AND status = 'v2_managed'${predicate}
      LIMIT 1${rowLock}`, exact ? [flowId, flowId] : [flowId]);
    return rows.length > 0;
  } catch (error) {
    const { code, errno, message } = (error ?? {}) as { code?: string; errno?: number; message?: string };
    // Pre-mailbox schemas cannot have a v2 owner. Any other failure must block admission.
    const missing = tx.dbType === 'sqlite'
      ? (code === 'ERR_SQLITE_ERROR' || code === 'SQLITE_ERROR') && message === 'no such table: flow_retry_requests'
      : tx.dbType === 'mysql' && (code === 'ER_NO_SUCH_TABLE' || errno === 1146)
        && /^Table '[^']+\.flow_retry_requests' doesn't exist$/.test(message ?? '');
    if (missing) return false;
    throw error;
  }
}

const parentRowLock = (tx: IDatabase) => tx.dbType === 'mysql' ? ' FOR UPDATE' : '';

async function hasLegacyWriteOwner(tx: IDatabase, flowId: string, canonical: string | undefined, rowLock: string): Promise<boolean> {
  return await hasAuditedRetryOwner(tx, flowId, rowLock, { exact: true })
    || (canonical !== undefined && canonical !== flowId && await hasAuditedRetryOwner(tx, canonical, rowLock, { exact: true }));
}

/** Serialize legacy writers with audited registration. SQLite takes its writer
 * lock at BEGIN IMMEDIATE; MySQL must lock the parent before reading the mailbox.
 * Check both exact IDs when parent collation resolves an alias, even if a child
 * table uses different collation. A missing parent does not bypass the mailbox. */
export function withLegacyFlowWrite<T>(db: IDatabase, flowId: string, blocked: T, write: (tx: IDatabase, canonical: string | undefined) => Promise<T>): Promise<T> {
  return db.transaction(async tx => {
    const rowLock = parentRowLock(tx);
    const [parent] = await tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs WHERE flow_id = ?${rowLock}`, [flowId]);
    if (await hasLegacyWriteOwner(tx, flowId, parent?.flow_id, rowLock)) return blocked;
    return write(tx, parent?.flow_id);
  });
}

/** Only the locked parent is eligible for DML. Undefined means ownership fenced
 * the write; an ordinary missing row retains the historical zero-row result. */
export function updateLegacyRun(db: IDatabase, flowId: string, sets: string, values: unknown[],
  predicate?: string, predicateValues: unknown[] = []): Promise<ExecResult | undefined> {
  return withLegacyFlowWrite<ExecResult | undefined>(db, flowId, undefined, async (tx, canonical) => {
    if (canonical === undefined) return { affectedRows: 0 };
    return tx.exec(`UPDATE flow_runs SET ${sets} WHERE flow_id = ? AND ${exactFlowIdSql(tx)}${predicate ? ` AND ${predicate}` : ''}`,
      [...values, canonical, canonical, ...predicateValues]);
  });
}

/** Retry admission is the only operation allowed to reopen a settled run. */
export async function resumeRunForRetry(db: IDatabase, flowId: string, nextEpoch: number, stateJson?: string): Promise<RetryResumeOutcome> {
  expectedRetryEpoch(nextEpoch);
  if (nextEpoch < 1) throw new TypeError('retry epoch must advance to a positive safe integer');
  if (stateJson !== undefined) validateRetryCheckpoint(stateJson, nextEpoch);
  return db.transaction(async tx => {
    type SavedRun = { flow_id: string; status: string; retry_epoch: number; workflow_id: string; state_json: string | null; params_json: string | null };
    const rowLock = parentRowLock(tx);
    const [row] = await tx.query<SavedRun>(
      `SELECT flow_id, status, retry_epoch, workflow_id, state_json, params_json FROM flow_runs WHERE flow_id = ?${rowLock}`, [flowId],
    );
    if (!row) return 'not_found';
    if (await hasLegacyWriteOwner(tx, flowId, row.flow_id, rowLock)) return 'conflict';
    // A lost-response replay cannot replace checkpoints from the running generation.
    if (row.retry_epoch === nextEpoch && row.status === 'running') return 'resumed';
    if (row.retry_epoch !== nextEpoch - 1 || ['cancelled', 'canceled'].includes(row.status.trim().toLowerCase())) return 'conflict';
    const checkpoint = prepareRetryCheckpoint(row, nextEpoch, stateJson);
    const result = await tx.exec(
      `UPDATE flow_runs SET status = 'running', retry_epoch = ?, state_json = ?, params_json = ?, completed_at = NULL, gmt_modified = ?
       WHERE flow_id = ? AND ${exactFlowIdSql(tx)} AND LOWER(TRIM(status)) NOT IN ('cancelled', 'canceled') AND retry_epoch = ?`,
      [nextEpoch, checkpoint.stateJson, checkpoint.paramsJson, nowForDb(tx.dbType), row.flow_id, row.flow_id, nextEpoch - 1],
    );
    return result.affectedRows > 0 ? 'resumed' : 'conflict';
  });
}
