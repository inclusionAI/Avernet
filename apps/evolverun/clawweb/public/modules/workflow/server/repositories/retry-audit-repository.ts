import { Buffer } from 'node:buffer';
import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';

export type RetryAuditEventKey = {
  flowId: string;
  retryId: string;
  eventType: string;
  logicalId: string;
};

export type RetryAuditEvent = RetryAuditEventKey & {
  retryEpoch: number | null;
  nodeId: string | null;
  /** Unix milliseconds, as in ordinary run logs. */
  timestamp: number;
  message: string;
  /** JSON values only. The caller must validate and redact data before persistence. */
  details: Record<string, unknown>;
};

type RetryAuditRow = {
  event_id: string;
  retry_seq: number | string;
  retry_epoch: number | string | null;
  event_type: string;
  event_details_json: string;
  node_id: string | null;
  timestamp: number | string;
  message: string;
};

export class RetryAuditConflictError extends Error {
  constructor() {
    super('Retry audit event already exists with a different payload');
    this.name = 'RetryAuditConflictError';
  }
}

export function retryAuditEventId({ flowId, retryId, eventType, logicalId }: RetryAuditEventKey): string {
  // All producers share one terminal event identity, independent of outcome.
  const identity = eventType === 'retry_finished' ? [flowId, retryId, eventType]
    : [flowId, retryId, eventType, logicalId];
  return createHash('sha256').update(JSON.stringify(identity)).digest('hex');
}

function canonicalJsonValue(value: unknown, depth = 0): unknown {
  if (depth > 64) throw new Error('Retry audit event details are nested too deeply');
  if (value === null || typeof value === 'boolean' || typeof value === 'string'
    || (typeof value === 'number' && Number.isFinite(value))) return value;
  if (Array.isArray(value)) return Array.from(value, item => canonicalJsonValue(item, depth + 1));
  if (typeof value === 'object' && value !== null && [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
    const object = value as Record<string, unknown>;
    return Object.fromEntries(Object.keys(object).sort().map(key => [key, canonicalJsonValue(object[key], depth + 1)]));
  }
  throw new Error('Retry audit event details must contain only JSON values');
}

function validateEvent(event: RetryAuditEvent): void {
  if (typeof event.flowId !== 'string' || !event.flowId.trim()
    || typeof event.retryId !== 'string' || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(event.retryId)
    || typeof event.eventType !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/.test(event.eventType)
    || typeof event.logicalId !== 'string' || !event.logicalId.trim()
    || (event.nodeId !== null && (typeof event.nodeId !== 'string' || !event.nodeId.trim())))
    throw new Error('Invalid retry audit event identity');
  if (event.retryEpoch !== null && (!Number.isInteger(event.retryEpoch) || event.retryEpoch < 0 || event.retryEpoch > 2_147_483_647))
    throw new Error('Invalid retry audit epoch');
  if (!Number.isSafeInteger(event.timestamp) || event.timestamp < 0) throw new Error('Invalid retry audit timestamp');
  if (event.details === null || typeof event.details !== 'object' || Array.isArray(event.details))
    throw new Error('Retry audit event details must be a JSON object');
  if (typeof event.message !== 'string' || Buffer.byteLength(event.message, 'utf8') > 65_535)
    throw new Error('Retry audit event message exceeds the TEXT contract');
}

const currentRead = (db: IDatabase) => db.dbType === 'sqlite' ? '' : ' FOR UPDATE';

async function findById(db: IDatabase, flowId: string, retryId: string, eventId: string, lock: boolean): Promise<RetryAuditRow | null> {
  const rows = await db.query<RetryAuditRow>(`SELECT event_id, retry_seq, retry_epoch, event_type, event_details_json, node_id, timestamp, message
    FROM run_logs WHERE flow_id = ? AND retry_id = ? AND event_id = ?${lock ? currentRead(db) : ''}`, [flowId, retryId, eventId]);
  return rows[0] ?? null;
}

/** Scoped lookup. When used to make a write decision in an existing transaction,
 * pass lock=true after locking the matching request to avoid a stale MySQL snapshot. */
export function findRetryAuditEvent(db: IDatabase, key: RetryAuditEventKey, lock = false): Promise<RetryAuditRow | null> {
  return findById(db, key.flowId, key.retryId, retryAuditEventId(key), lock);
}

function positiveSequence(sequence: number | string): number {
  const result = Number(sequence);
  if (!Number.isSafeInteger(result) || result < 1) throw new Error('Invalid retry audit sequence');
  return result;
}

function matchesPersistedPayload(existing: RetryAuditRow, event: RetryAuditEvent, detailsJson: string): boolean {
  const epoch = existing.retry_epoch === null ? null : Number(existing.retry_epoch);
  return epoch === event.retryEpoch && existing.event_type === event.eventType && existing.node_id === event.nodeId
    && existing.message === event.message && existing.event_details_json === detailsJson;
}

function persistedInteger(value: unknown): number | undefined {
  const parsed = typeof value === 'string' && /^(?:0|[1-9][0-9]*)$/.test(value) ? Number(value) : value;
  return typeof parsed === 'number' && Number.isSafeInteger(parsed) ? parsed : undefined;
}

/** Match the actual immutable audit row in addition to a separate transport
 * receipt. A producer's occurrence time is stable (unlike some server replays). */
export function matchesPersistedRetryObservation(row: RetryAuditRow, event: RetryAuditEvent): boolean {
  return (persistedInteger(row.retry_seq) ?? 0) > 0 && persistedInteger(row.timestamp) === event.timestamp
    && matchesPersistedPayload(row, event, JSON.stringify(canonicalJsonValue(event.details)));
}

function replayReceipt(existing: RetryAuditRow, event: RetryAuditEvent, detailsJson: string) {
  if (!matchesPersistedPayload(existing, event, detailsJson)) throw new RetryAuditConflictError();
  return { eventId: existing.event_id, retrySeq: positiveSequence(existing.retry_seq), inserted: false };
}

function isDuplicateEventInsert(error: unknown, dbType: IDatabase['dbType']): boolean {
  const { code, errno } = (error ?? {}) as { code?: string; errno?: number };
  return dbType === 'sqlite' ? code === 'SQLITE_CONSTRAINT_UNIQUE'
    : (dbType === 'mysql' || dbType === 'zdas') && (code === 'ER_DUP_ENTRY' || errno === 1062);
}

/** Caller must hold the matching flow_retry_requests row lock in an open transaction
 * (BEGIN IMMEDIATE on SQLite). State changes, sequence allocation and the insert
 * commit together. Propagate every failure so the transaction rolls back. */
export async function appendRetryAudit(tx: IDatabase, event: RetryAuditEvent): Promise<{ eventId: string; retrySeq: number; inserted: boolean }> {
  validateEvent(event);
  const detailsJson = JSON.stringify(canonicalJsonValue(event.details));
  if (Buffer.byteLength(detailsJson, 'utf8') > 65_535) throw new Error('Retry audit event details exceed the TEXT contract');
  const eventId = retryAuditEventId(event);
  const [request] = await tx.query<{ audit_next_seq: number | string | null; flow_id: string; request_id: string }>(
    `SELECT audit_next_seq, flow_id, request_id FROM flow_retry_requests WHERE flow_id = ? AND request_id = ?${currentRead(tx)}`,
    [event.flowId, event.retryId],
  );
  if (!request || request.flow_id !== event.flowId || request.request_id !== event.retryId)
    throw new Error('Retry audit requires a matching persisted request');
  // Existing events are immutable. Avoid a locking search for a missing key
  // (InnoDB would gap-lock other requests' inserts between adjacent keys).
  const existing = await findById(tx, event.flowId, event.retryId, eventId, false);
  if (existing) return replayReceipt(existing, event, detailsJson);

  const retrySeq = positiveSequence(request.audit_next_seq ?? 1);
  if (!Number.isSafeInteger(retrySeq + 1)) throw new Error('Retry audit sequence exhausted');

  // seq is the legacy console-log field; audit ordering is defined by retry_seq.
  // Use a reserved display value, not a BIGINT sequence in an old INT column.
  try {
    const inserted = await tx.exec(`INSERT INTO run_logs (flow_id, node_id, level, source, message, timestamp, seq,
        retry_id, retry_epoch, event_type, event_id, retry_seq, event_details_json)
      VALUES (?, ?, 'info', 'workflow-retry', ?, ?, 0, ?, ?, ?, ?, ?, ?)`, [
      event.flowId, event.nodeId, event.message, event.timestamp, event.retryId, event.retryEpoch,
      event.eventType, eventId, retrySeq, detailsJson,
    ]);
    if (inserted.affectedRows !== 1) throw new Error('Retry audit insert did not persist one event');
  } catch (error) {
    if (!isDuplicateEventInsert(error, tx.dbType)) throw error;
    // A MySQL snapshot opened before the caller acquired the request lock
    // can miss a committed event. Confirm the exact ID using a current read.
    const duplicate = await findById(tx, event.flowId, event.retryId, eventId, true);
    if (!duplicate) throw error;
    return replayReceipt(duplicate, event, detailsJson);
  }

  const updated = await tx.exec(`UPDATE flow_retry_requests SET audit_next_seq = ?
    WHERE flow_id = ? AND request_id = ? AND COALESCE(audit_next_seq, 1) = ?`,
  [retrySeq + 1, event.flowId, event.retryId, retrySeq]);
  if (updated.affectedRows !== 1) throw new Error('Retry audit sequence allocation did not update one request');
  return { eventId, retrySeq, inserted: true };
}
