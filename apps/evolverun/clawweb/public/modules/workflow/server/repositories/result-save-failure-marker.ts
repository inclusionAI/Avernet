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
 * could never have stored this marker and retain legacy compatibility. */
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
