import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasAuditedRetryOwner } from './legacy-retry-write-fence.js';
import { exactRecoveryColumn } from './run-recovery-retry-admission.js';

export const RESULT_SAVE_BLOCK_REASON = '节点执行结果未能确认保存；为避免重复执行，已暂停，请先核对本次执行。';

export type ResultSaveBlockOutcome = 'applied' | 'already_applied' | 'conflict' | 'not_found' | 'unsupported';
export type ResultSaveBlockInput = Readonly<{
  flowId: string; nodeId: string; attempt: number; retryEpoch: number; dispatchToken: string;
}>;

export type ResultSaveParentRow = { workflow_id: string; status: string; retry_epoch: number | string | null; completed_at: unknown };
export type ResultSaveNodeRow = {
  id: number | string; workflow_id: string; status: string; version: number | string; completed_at: unknown;
  error_text: string | null; system_context_json: string | null; executor_type?: string | null;
};
const eligibleParentStatuses = new Set(['running', 'waiting', 'blocked']);

export function readDispatchContext(json: string | null | undefined): Record<string, unknown> | undefined {
  if (typeof json !== 'string') return;
  try {
    const context: unknown = JSON.parse(json);
    if (context !== null && typeof context === 'object' && !Array.isArray(context)) return context as Record<string, unknown>;
  } catch { /* Malformed persisted context cannot prove dispatch ownership. */ }
}

export function readDispatchEpoch(context: Record<string, unknown> | undefined, missingEpoch?: 0): number | undefined {
  if (!context || !Object.hasOwn(context, 'resultSaveRetryEpoch')) return missingEpoch;
  const epoch = context.resultSaveRetryEpoch;
  if (typeof epoch === 'number' && Number.isSafeInteger(epoch) && epoch >= 0) return epoch;
}

export function resultSaveInteger(value: number | string): number {
  return typeof value === 'string' && !/^\d+$/.test(value) ? NaN : Number(value);
}

export function isMissingFenceColumn(db: IDatabase, error: unknown): boolean {
  const { code, message } = (error ?? {}) as { code?: string; message?: string };
  return db.dbType === 'sqlite'
    ? code === 'SQLITE_ERROR' && /^no such column: (version|retry_epoch|system_context_json)$/.test(message ?? '')
    : code === 'ER_BAD_FIELD_ERROR' && /^Unknown column '(version|retry_epoch|system_context_json)' in 'field list'$/.test(message ?? '');
}

export function hasNoNodeCompletion(value: unknown): boolean {
  // The tracker uses 0 when it resets an attempt; that is not a completion timestamp.
  return value === null || value === 0 || value === '0';
}

export function readResultSaveParents(tx: IDatabase, flowId: string): Promise<ResultSaveParentRow[]> {
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  return tx.query<ResultSaveParentRow>(`SELECT workflow_id, status, retry_epoch, completed_at FROM flow_runs
    WHERE flow_id = ? AND ${exactRecoveryColumn(tx, 'flow_id')} LIMIT 2${lock}`, [flowId, flowId]);
}

type ResultSaveTarget = {
  parent: ResultSaveParentRow;
  row: ResultSaveNodeRow | undefined;
  hasCurrentHigherAttempt: () => Promise<boolean>;
};

export async function readResultSaveTarget(tx: IDatabase, input: ResultSaveBlockInput, includeExecutor = false) {
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const node = `flow_id = ? AND ${exactRecoveryColumn(tx, 'flow_id')} AND node_id = ? AND ${exactRecoveryColumn(tx, 'node_id')}`;
  const scope = [input.flowId, input.flowId, input.nodeId, input.nodeId, input.attempt];
  const [row, duplicate] = await tx.query<ResultSaveNodeRow>(`SELECT id, workflow_id, status, version, completed_at, error_text, system_context_json${includeExecutor ? ', executor_type' : ''}
    FROM node_executions WHERE ${node} AND attempt = ? LIMIT 2${lock}`, scope);
  return { row: row as ResultSaveNodeRow | undefined, duplicate: duplicate as ResultSaveNodeRow | undefined, hasCurrentHigherAttempt: async () => {
    // Manual retries can reset attempt numbers. Ignore higher attempts only
    // with positive evidence that each is from a strictly older epoch.
    const higher = await tx.query<Pick<ResultSaveNodeRow, 'system_context_json'>>(`SELECT system_context_json
      FROM node_executions WHERE ${node} AND attempt > ?${lock}`, scope);
    return higher.some(item => {
      const epoch = readDispatchEpoch(readDispatchContext(item.system_context_json));
      return epoch === undefined || epoch >= input.retryEpoch;
    });
  } };
}

export async function withResultSaveTarget(db: IDatabase, input: ResultSaveBlockInput,
  write: (tx: IDatabase, target: ResultSaveTarget) => Promise<ResultSaveBlockOutcome>,
  includeExecutor = false,
): Promise<ResultSaveBlockOutcome> {
  if (db.dbType === 'noop') return 'unsupported';
  try {
    return await db.transaction<ResultSaveBlockOutcome>(async tx => {
      // Same parent-first lock order as admission, cancellation and audited retry writes.
      // SQLite already owns the writer lock (BEGIN IMMEDIATE); MySQL/ZDAS use current reads.
      const [parent, duplicateParent] = await readResultSaveParents(tx, input.flowId);
      if (!parent) return 'not_found';
      if (duplicateParent || !eligibleParentStatuses.has(parent.status) || parent.completed_at !== null
        || resultSaveInteger(parent.retry_epoch ?? 0) !== input.retryEpoch) return 'conflict';
      if (await hasAuditedRetryOwner(tx, input.flowId)) return 'conflict';

      const { row, duplicate, hasCurrentHigherAttempt } = await readResultSaveTarget(tx, input, includeExecutor);
      if (duplicate || (row && row.workflow_id !== parent.workflow_id)) return 'conflict';
      return write(tx, { parent, row, hasCurrentHigherAttempt });
    });
  } catch (error) {
    // A known old schema cannot safely implement this write. Never substitute an unguarded update.
    if (isMissingFenceColumn(db, error)) return 'unsupported';
    throw error;
  }
}

export function resultSaveVersion(row: Pick<ResultSaveNodeRow, 'id' | 'version'>): [id: number, version: number] | undefined {
  const id = resultSaveInteger(row.id);
  const version = resultSaveInteger(row.version);
  if (Number.isSafeInteger(id) && id >= 1 && Number.isSafeInteger(version)
    && version >= 1 && version < Number.MAX_SAFE_INTEGER) return [id, version];
}

/** Block the current dispatch projection only; this is not node completion or a retry. */
export function blockNodeResultSave(db: IDatabase, input: ResultSaveBlockInput): Promise<ResultSaveBlockOutcome> {
  return withResultSaveTarget(db, input, async (tx, { row, hasCurrentHigherAttempt }) => {
    if (!row) return 'not_found';
    if (!hasNoNodeCompletion(row.completed_at)) return 'conflict';
    const context = readDispatchContext(row.system_context_json);
    if (!context || !Object.hasOwn(context, 'resultSaveDispatchToken') || context.resultSaveDispatchToken !== input.dispatchToken
      || readDispatchEpoch(context, 0) !== input.retryEpoch) return 'conflict';
    const alreadyApplied = row.status === 'blocked' && row.error_text === RESULT_SAVE_BLOCK_REASON;
    if (!alreadyApplied && row.status !== 'running') return 'conflict';
    if (await hasCurrentHigherAttempt()) return 'conflict';
    if (alreadyApplied) return 'already_applied';
    const cas = resultSaveVersion(row);
    if (!cas) return 'conflict';
    const result = await tx.exec(`UPDATE node_executions
      SET status = 'blocked', error_text = ?, version = version + 1, gmt_modified = ?
      WHERE id = ? AND version = ? AND ${exactRecoveryColumn(tx, 'status')} AND (completed_at IS NULL OR completed_at = 0)`,
    [RESULT_SAVE_BLOCK_REASON, tx.dialect.now(), ...cas, 'running']);
    if (result.affectedRows === 1) return 'applied';
    if (result.affectedRows === 0) return 'conflict';
    throw new Error('Invalid result-save block affectedRows');
  });
}
