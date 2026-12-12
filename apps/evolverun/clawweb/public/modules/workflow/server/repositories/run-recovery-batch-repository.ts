import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import {
  hasRecoveryBatchActiveKey, recoveryBatchActiveKey, recoveryBatchTable,
} from '@avernet/clawweb-shared/server/schema-run-recovery-batch';
import { probeLegacyRunRecoveryBatchSource } from '../services/run-recovery-batch/source-schema.js';
import type { RecoveryAttempt, RecoveryStoredBatch, RecoveryStoredItem, RecoveryTarget } from '../services/run-recovery-batch/types.js';

export interface RecoveryBatchRow {
  scope: string;
  ownerId: string;
  id: string;
  expiresAt: number;
  kind: 'preview' | 'batch';
  revision: number;
  batch: RecoveryStoredBatch;
}

type StoredRow = {
  scope: string | Buffer;
  owner_id: string;
  batch_id: string | Buffer;
  expires_at_ms: number | string;
  kind: RecoveryBatchRow['kind'];
  revision: number | string;
  batch_json: string;
};

const columns = 'scope, owner_id, batch_id, expires_at_ms, kind, revision, batch_json';
const PREVIEW_PURGE_LIMIT = 200;

function decode(row: StoredRow): RecoveryBatchRow {
  return {
    scope: row.scope.toString(), ownerId: row.owner_id, id: row.batch_id.toString(),
    expiresAt: Number(row.expires_at_ms), kind: row.kind, revision: Number(row.revision),
    batch: JSON.parse(row.batch_json) as RecoveryStoredBatch,
  };
}

function encodeTarget({ flowId, completedAt, epoch }: RecoveryTarget): RecoveryTarget {
  return { flowId, completedAt, epoch };
}

function encodeAttempt(attempt: RecoveryAttempt | null): RecoveryAttempt | null {
  if (!attempt) return null;
  const { requestId, startedAt, checkedAt, target, botId, sessionId, messageId } = attempt;
  return { requestId, startedAt, checkedAt, target: encodeTarget(target), botId, sessionId, messageId };
}

function encodeItem(item: RecoveryStoredItem): RecoveryStoredItem {
  const { flowId, completedAt, nodeId, status, detail, round, newFlowId, target, attempt, fingerprint, history } = item;
  return {
    flowId, completedAt, nodeId, status, detail, round, newFlowId, target: encodeTarget(target), fingerprint,
    attempt: encodeAttempt(attempt),
    history: history?.map(({ round, status, detail, newFlowId, attempt }) =>
      ({ round, status, detail, newFlowId, attempt: encodeAttempt(attempt) })),
  };
}

// Select fields explicitly instead of serializing a run, request, or adapter result
// that happens to be structurally assignable to RecoveryStoredBatch.
function encode(batch: RecoveryStoredBatch): string {
  const { batchId, workflowId, mode, from, to, maxRounds, intervalSeconds, currentRound,
    status, stopRequested, nextRoundAt, items, range } = batch;
  const snapshot: RecoveryStoredBatch = { batchId, workflowId, mode, from, to, maxRounds, intervalSeconds,
    currentRound, status, stopRequested, nextRoundAt, items: items.map(encodeItem) };
  if (range) {
    const { page, to, beforeId, previous: { scanned, sent, succeeded, failed, skipped, unknown } } = range;
    snapshot.range = { page, to, beforeId, previous: { scanned, succeeded, failed, skipped, unknown,
      ...(sent !== undefined && { sent }) } };
  }
  return JSON.stringify(snapshot);
}

function activeScopeConflict(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  const { code, errno, sqlMessage } = error as Error & { code?: string; errno?: number; sqlMessage?: string };
  if (code === 'SQLITE_CONSTRAINT_UNIQUE') {
    return error.message === `UNIQUE constraint failed: ${recoveryBatchTable}.active_scope`;
  }
  if (code !== 'ER_DUP_ENTRY' && errno !== 1062) return false;
  const key = /\bfor key ['`"]([^'`"]+)['`"]$/i.exec(sqlMessage ?? error.message)?.[1];
  return key === recoveryBatchActiveKey || key === `${recoveryBatchTable}.${recoveryBatchActiveKey}`;
}

/** Persists the service's metadata-only batch snapshot, never raw run parameters or callback data. */
export class RunRecoveryBatchRepository {
  constructor(private readonly db: IDatabase, private readonly options?: { launchOrigin: 'legacy-no-column' }) {}

  /** Read-only readiness probe for managed hosts. Never creates schema on the request path. */
  async ensureAvailable(): Promise<boolean> {
    if (this.db.dbType === 'noop') return false;
    try {
      await this.db.query(`SELECT ${columns}, active_scope, started_at_ms, updated_at_ms FROM ${recoveryBatchTable} LIMIT 0`);
      if (this.options?.launchOrigin === 'legacy-no-column') await probeLegacyRunRecoveryBatchSource(this.db);
      else await this.db.query('SELECT launch_origin_json FROM flow_runs LIMIT 0');
      return await hasRecoveryBatchActiveKey(this.db);
    } catch {
      return false;
    }
  }

  async insertPreview(input: { scope: string; ownerId: string; expiresAt: number; batch: RecoveryStoredBatch }, now: number): Promise<void> {
    const result = await this.db.exec(`INSERT INTO ${recoveryBatchTable}
      (scope, owner_id, batch_id, expires_at_ms, kind, revision, batch_json, updated_at_ms)
      VALUES (?, ?, ?, ?, 'preview', 0, ?, ?)`,
    [input.scope, input.ownerId, input.batch.batchId, input.expiresAt, encode(input.batch), now]);
    if (result.affectedRows !== 1) throw new Error('Run recovery preview insert was not confirmed');
  }

  /** Drop a bounded page of expired, unconfirmed previews. Activated history is never purged. */
  async purgeExpiredPreviews(now: number): Promise<number> {
    const expired = "WHERE kind = 'preview' AND expires_at_ms <= ? ORDER BY expires_at_ms, batch_id LIMIT ?";
    const sql = this.db.dbType === 'sqlite'
      ? `DELETE FROM ${recoveryBatchTable} WHERE kind = 'preview' AND batch_id IN (
          SELECT batch_id FROM ${recoveryBatchTable} ${expired})`
      : `DELETE FROM ${recoveryBatchTable} ${expired}`;
    return (await this.db.exec(sql, [now, PREVIEW_PURGE_LIMIT])).affectedRows;
  }

  async find(scope: string, id: string): Promise<RecoveryBatchRow | null> {
    const [row] = await this.db.query<StoredRow>(`SELECT ${columns} FROM ${recoveryBatchTable}
      WHERE scope = ? AND batch_id = ?`, [scope, id]);
    return row ? decode(row) : null;
  }

  async latest(scope: string): Promise<RecoveryBatchRow | null> {
    const [row] = await this.db.query<StoredRow>(`SELECT ${columns} FROM ${recoveryBatchTable}
      WHERE scope = ? AND kind = 'batch' ORDER BY started_at_ms DESC, batch_id DESC LIMIT 1`, [scope]);
    return row ? decode(row) : null;
  }

  async active(prefix: string, limit: number): Promise<RecoveryBatchRow[]> {
    // Escape LIKE wildcards in bound input. SQLite LIKE folds ASCII even under
    // BINARY collation, so verify its prefix's exact bytes as well.
    const pattern = `${prefix.replace(/[!%_]/g, '!$&')}%`;
    const sqlite = this.db.dbType === 'sqlite';
    const exact = sqlite ? ' AND substr(active_scope, 1, length(?)) = ?' : '';
    const rows = await this.db.query<StoredRow>(`SELECT ${columns} FROM ${recoveryBatchTable}
      WHERE active_scope IS NOT NULL AND active_scope LIKE ? ESCAPE '!'${exact} AND kind = 'batch'
      ORDER BY updated_at_ms, batch_id LIMIT ?`, [pattern, ...(sqlite ? [prefix, prefix] : []), limit]);
    return rows.map(decode);
  }

  async activate(row: RecoveryBatchRow, batch: RecoveryStoredBatch, now: number): Promise<boolean> {
    if (row.kind !== 'preview' || batch.batchId !== row.id) return false;
    try {
      const result = await this.db.exec(`UPDATE ${recoveryBatchTable}
        SET kind = 'batch', active_scope = ?, batch_json = ?, started_at_ms = ?, updated_at_ms = ?, revision = revision + 1
        WHERE scope = ? AND batch_id = ? AND kind = 'preview' AND revision = ? AND expires_at_ms > ?`,
      [batch.status === 'running' ? row.scope : null, encode(batch), now, now, row.scope, row.id, row.revision, now]);
      return result.affectedRows === 1;
    } catch (error) {
      if (activeScopeConflict(error)) return false;
      throw error;
    }
  }

  async save(row: RecoveryBatchRow, batch: RecoveryStoredBatch, now: number): Promise<boolean> {
    if (row.kind !== 'batch' || batch.batchId !== row.id) return false;
    const running = batch.status === 'running' ? 1 : 0;
    const result = await this.db.exec(`UPDATE ${recoveryBatchTable}
      SET batch_json = ?, updated_at_ms = ?, revision = revision + 1,
          active_scope = CASE WHEN ? = 1 THEN active_scope ELSE NULL END
      WHERE scope = ? AND batch_id = ? AND kind = 'batch' AND revision = ? AND (? = 0 OR active_scope IS NOT NULL)`,
    [encode(batch), now, running, row.scope, row.id, row.revision, running]);
    return result.affectedRows === 1;
  }
}
