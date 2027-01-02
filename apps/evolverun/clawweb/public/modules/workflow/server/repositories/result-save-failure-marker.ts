import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';

export const RESULT_SAVE_FAILURE_REASON = '节点执行结果未能确认保存；本次流程已失败，为避免重复执行，请先核对本次执行。';
export const RESULT_SAVE_FAILURE_CODE = 'result_save_failed';

export type ResultSaveFailureTarget = { nodeId: string; attempt: number; dispatchToken: string };

/** Same canonical identity in the HTTP and direct SQL adapters. */
export function resultSaveFailureId(flowId: string, retryEpoch: number, targets: readonly ResultSaveFailureTarget[]): string {
  const attempts = targets.map(({ nodeId, attempt, dispatchToken }) => ({ nodeId, attempt, dispatchToken }))
    .sort((a, b) => a.nodeId < b.nodeId ? -1 : a.nodeId > b.nodeId ? 1 : 0);
  return createHash('sha256').update(JSON.stringify({ flowId, retryEpoch, attempts }), 'utf8').digest('hex');
}

export function readResultSaveFailure(json: unknown): Record<string, unknown> | undefined {
  if (typeof json !== 'string') return;
  try {
    const marker: unknown = JSON.parse(json);
    if (!marker || typeof marker !== 'object' || Array.isArray(marker)) return;
    const value = marker as Record<string, unknown>;
    if (value.reason === RESULT_SAVE_FAILURE_CODE && value.resultSaveUnconfirmed === true
      && typeof value.retryEpoch === 'number' && Number.isSafeInteger(value.retryEpoch) && value.retryEpoch >= 0
      && typeof value.failureId === 'string' && value.failureId.length === 64 && /^[0-9a-f]{64}$/i.test(value.failureId)) return value;
  } catch { /* A legacy business result is not a failure marker. */ }
}

/** Must be called while holding the parent lock. Old schemas without result_json
 * could never have stored this marker and retain legacy compatibility.
 *
 * The FOR UPDATE current read is intentional even though the caller already holds the
 * parent X-lock: under MySQL REPEATABLE READ a consistent (non-locking) SELECT reads from
 * the transaction snapshot established by the first read, not the latest committed data.
 * A retry-admission transaction can lock several candidate runs in one transaction (see
 * run-id-retry-mailbox batch claim); the first candidate's marker read establishes the
 * snapshot, and a subsequent candidate's marker may be committed by another connection
 * after that snapshot but before its parent row is locked. A locking current read here
 * is what observes that freshly committed marker, so the admission CAS does not race a
 * marked run onto a worker. FOR UPDATE on a row the transaction already holds an X-lock
 * on does not wait; it only promotes the read to a current read that bypasses the snapshot. */
export async function hasResultSaveFailure(tx: IDatabase, flowId: string): Promise<boolean> {
  try {
    const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
    const rows = await tx.query<{ result_json: string | null }>(`SELECT result_json FROM flow_runs WHERE flow_id = ?${lock}`, [flowId]);
    return rows.some(row => !!readResultSaveFailure(row.result_json));
  } catch (error) {
    const { code, message } = (error ?? {}) as { code?: string; message?: string };
    if (tx.dbType === 'sqlite' && code === 'SQLITE_ERROR' && message === 'no such column: result_json') return false;
    if (tx.dialect.driver === 'mysql2' && code === 'ER_BAD_FIELD_ERROR' && message === "Unknown column 'result_json' in 'field list'") return false;
    throw error;
  }
}

/** Non-locking fast path for the same marker check, run on the root connection BEFORE the
 * retry-admission/closeout transaction opens. The result-save-failure marker is terminal
 * and monotonic: it is written in the single update that transitions the run to 'failed'
 * (see node-result-save-failed.ts), terminal status never moves off 'failed', and a marked
 * run is rejected at retry admission before it can retry to 'running', so once present it
 * stays present. Therefore a positive result here is durable — a run already marked can
 * short-circuit the whole parent-locked transaction (no row lock taken, no big field read
 * under lock), which removes the contention hot spot when concurrent closeout/callback/
 * retry pile up on the same stuck run. A negative result is NOT authoritative (a concurrent
 * failure marker could be written between this read and the parent-lock acquisition), so
 * callers must still run the authoritative hasResultSaveFailure(tx, ...) under the parent
 * lock. Read errors and legacy schemas without result_json return false so the caller falls
 * back to the locked path. Old schemas could never have stored this marker. */
export async function isResultSaveFailureMarked(db: IDatabase, flowId: string): Promise<boolean> {
  try {
    const rows = await db.query<{ result_json: string | null }>(`SELECT result_json FROM flow_runs WHERE flow_id = ?`, [flowId]);
    return rows.some(row => !!readResultSaveFailure(row.result_json));
  } catch (error) {
    const { code, message } = (error ?? {}) as { code?: string; message?: string };
    if (db.dbType === 'sqlite' && code === 'SQLITE_ERROR' && message === 'no such column: result_json') return false;
    if (db.dialect.driver === 'mysql2' && code === 'ER_BAD_FIELD_ERROR' && message === "Unknown column 'result_json' in 'field list'") return false;
    if (isMissingFlowRunsTable(db, error)) return false;
    return false;
  }
}

/** Only exact absence of the requested table is a supported old-schema compatibility path. */
function isMissingFlowRunsTable(db: IDatabase, error: unknown): boolean {
  const { code, errno, message } = (error ?? {}) as { code?: string; errno?: number; message?: string };
  if (db.dbType === 'sqlite') return code === 'SQLITE_ERROR' && message === 'no such table: flow_runs';
  if (db.dialect.driver !== 'mysql2' || (code !== 'ER_NO_SUCH_TABLE' && errno !== 1146) || typeof message !== 'string') return false;
  return /^Table '[^']+' doesn't exist$/i.test(message) && message.toLowerCase().endsWith(".flow_runs' doesn't exist");
}
