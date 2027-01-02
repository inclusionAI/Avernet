import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasResultSaveFailure } from './result-save-failure-marker.js';

/** Write decisions require the parent lock used by v2 registration. Read-only
 * displays may opt out of locking; use only original mailbox columns either way. */
export async function hasAuditedRetryOwner(tx: IDatabase, flowId: string, lock = true): Promise<boolean> {
  try {
    const rows = await tx.query(`SELECT 1 FROM flow_retry_requests WHERE flow_id = ? AND status = 'v2_managed'
      LIMIT 1${lock && tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId]);
    return rows.length > 0;
  } catch (error) {
    if (isMissingLegacyTable(tx, error, 'flow_retry_requests')) return false;
    throw error;
  }
}

/** Only exact absence of the requested table is a supported old-schema fallback. */
export function isMissingLegacyTable(tx: IDatabase, error: unknown, table: string): boolean {
  const { code, errno, message } = (error ?? {}) as { code?: string; errno?: number; message?: string };
  if (tx.dbType === 'sqlite') return code === 'SQLITE_ERROR' && message === `no such table: ${table}`;
  if (tx.dialect.driver !== 'mysql2' || (code !== 'ER_NO_SUCH_TABLE' && errno !== 1146) || typeof message !== 'string') return false;
  return /^Table '[^']+' doesn't exist$/i.test(message) && message.toLowerCase().endsWith(`.${table}' doesn't exist`);
}

export function legacyFlowScope(tx: IDatabase, flowId: string, parentFlowId?: string): { sql: string; params: string[] } {
  const identity = tx.dialect.driver === 'mysql2' ? 'BINARY flow_id = BINARY ?' : 'flow_id COLLATE BINARY = ?';
  // Retain indexed lookups, but do not let a wider child-table collation touch
  // another run whose parent or mailbox was not part of this locked scope.
  const clause = `(flow_id = ? AND ${identity})`;
  if (parentFlowId === undefined || parentFlowId === flowId) return { sql: clause, params: [flowId, flowId] };
  return { sql: `(${clause} OR ${clause})`, params: [flowId, flowId, parentFlowId, parentFlowId] };
}

/** Serialize legacy writers with registration, admission and v2 execution.
 * Use the legacy UPDATE's collation to resolve the parent, not the v2 API's exact ID.
 * Preserve historical orphan writes, but still check for an ownership marker.
 * The callback must perform its SQL on tx, not on the root connection.
 *
 * The result-save-failure marker short-circuit lives only in the retry-admission entry
 * points (flow-retry-request-repository.create / resumeWithoutCheckpoint /
 * resumeWithCheckpoint / reconcileTerminalNodes), which are where concurrent retries pile
 * up on the same stuck run and drive the flow_runs FOR UPDATE lock contention. The legacy
 * write path is intentionally NOT given a pre-transaction root-connection read: that read
 * would race the live schema upgrade guarded by epoch-schema-race (a SELECT ... FROM
 * flow_runs fired before the parent lock would let ALTER TABLE retry_epoch slip in ahead
 * of an in-flight old-schema write) and would add an extra big-field read to every
 * non-marked legacy write. The authoritative hasResultSaveFailure below re-checks under
 * the parent lock with a current read. */
export async function withLegacyFlowWrite<T>(db: IDatabase, flowId: string, blocked: T,
  write: (tx: IDatabase, parentFlowId: string | undefined) => Promise<T>): Promise<T> {
  return db.transaction(async tx => {
    const [row] = await tx.query<{ flow_id: string }>(`SELECT flow_id FROM flow_runs
      WHERE flow_id = ?${tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''}`, [flowId]);
    if ((row && await hasResultSaveFailure(tx, row.flow_id)) || await hasAuditedRetryOwner(tx, flowId)
      || (row && row.flow_id !== flowId && await hasAuditedRetryOwner(tx, row.flow_id))) return blocked;
    return write(tx, row?.flow_id);
  });
}
