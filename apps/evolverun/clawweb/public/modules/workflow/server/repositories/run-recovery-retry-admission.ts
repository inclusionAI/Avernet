import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';

export type RecoveryRetryAdmission = Readonly<{ requestId: string; nodeId: string }>;
export type RecoveryRetryReceiptSelector = RecoveryRetryAdmission & Readonly<{ epoch: number }>;
export type RecoveryRetryIdentity = RecoveryRetryReceiptSelector & Readonly<{ flowId: string }>;
type RecoveryRetryDeviceOperation = Readonly<{ timestamp: number } & (
  { operation: 'GET' } | { operation: 'PUT'; checkpoint: string }
)>;
export type RecoveryRetryDeviceEvidence = RecoveryRetryDeviceOperation & Readonly<{ signature: string }>;
export class RecoveryRetryDeviceUnauthorized extends Error {}

export function recoveryRetryDeviceProofMessage({ flowId, epoch, nodeId, requestId }: RecoveryRetryIdentity,
  evidence: RecoveryRetryDeviceOperation): string {
  const checkpoint = evidence.operation === 'PUT' ? createHash('sha256').update(evidence.checkpoint).digest('hex') : null;
  return JSON.stringify(['clawweb-retry-device-v1', evidence.timestamp, evidence.operation, flowId, epoch, nodeId, requestId, checkpoint]);
}

/** Enterprise-owned, read-only grant lookup. Admission passes its locked transaction handle. */
export type RecoveryRetryAuthorization = (db: IDatabase, input: RecoveryRetryIdentity, evidence?: RecoveryRetryDeviceEvidence) => Promise<boolean>;
export const RECOVERY_RETRY_EVENT = 'node_recovery_retry_admitted';
const RUN_IDENTIFIER = /^[A-Za-z0-9_][A-Za-z0-9_.:~-]{0,254}$/;
const REQUEST_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;

export function validRecoveryRunToken(value: unknown): value is string {
  return typeof value === 'string' && RUN_IDENTIFIER.test(value);
}

export function isRecoveryRetryAdmission(value: unknown): value is RecoveryRetryAdmission {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== 2) return false;
  const { requestId, nodeId } = value as Record<string, unknown>;
  return typeof requestId === 'string' && REQUEST_ID.test(requestId) && validRecoveryRunToken(nodeId);
}

export const recoveryRetryEventId = (epoch: number, requestId: string) => `cortex-retry-admitted:${epoch}:${requestId}`;

export function exactRecoveryColumn(db: IDatabase, column: string, operand = '?'): string {
  return db.dialect.driver === 'mysql2' ? `BINARY ${column} = BINARY ${operand}` : `${column} COLLATE BINARY = ${operand}`;
}

type ReceiptRow = { event_id: string; node_id: string | null; data_json: unknown };

function matchesWatermarkedReceipt(rows: ReceiptRow[], { epoch, nodeId, requestId }: RecoveryRetryReceiptSelector): boolean {
  return rows.length === 1 && rows[0].event_id === recoveryRetryEventId(epoch, requestId)
    && rows[0].node_id === nodeId && recoveryReceiptBaseline(rows[0].data_json, epoch, requestId) !== undefined;
}

/** Capability checks only flow identity; a receipt checks admission, not live run state. */
export async function hasRecoveryRetryReadback(db: IDatabase, flowId: string, receipt?: RecoveryRetryReceiptSelector): Promise<boolean> {
  const exact = (column: string) => exactRecoveryColumn(db, column);
  const params = [flowId, flowId];
  if (!receipt) return (await db.query(`SELECT 1 FROM flow_runs r WHERE r.flow_id = ? AND ${exact('r.flow_id')} LIMIT 1`, params)).length === 1;
  // Read the unique epoch receipt and its run's workflow identity in one snapshot.
  const rows = await db.query<ReceiptRow>(`SELECT e.event_id, e.node_id, e.data_json FROM flow_runs r
    JOIN flow_events e ON ${exactRecoveryColumn(db, 'e.flow_id', 'r.flow_id')}
      AND ${exactRecoveryColumn(db, 'e.workflow_id', 'r.workflow_id')}
    WHERE r.flow_id = ? AND ${exact('r.flow_id')} AND e.flow_id = ?
      AND ${exact('e.event_type')} AND e.event_id LIKE ? LIMIT 2`,
  [...params, flowId, RECOVERY_RETRY_EVENT, `${recoveryRetryEventId(receipt.epoch, '')}%`]);
  return matchesWatermarkedReceipt(rows, receipt);
}

export async function findRecoveryRetryReceipt(tx: IDatabase, identity: { flowId: string; workflowId: string },
  epoch: number, recovery: RecoveryRetryAdmission): Promise<boolean> {
  const exact = (column: string) => exactRecoveryColumn(tx, column);
  const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
  const rows = await tx.query<ReceiptRow>(`SELECT event_id, node_id, data_json FROM flow_events
    WHERE flow_id = ? AND ${exact('flow_id')} AND ${exact('workflow_id')}
      AND ${exact('event_type')} AND event_id LIKE ? LIMIT 2${lock}`,
  [identity.flowId, identity.flowId, identity.workflowId, RECOVERY_RETRY_EVENT, `${recoveryRetryEventId(epoch, '')}%`]);
  return matchesWatermarkedReceipt(rows, { epoch, ...recovery });
}

/** A legacy command cannot borrow a generation already admitted for a different, fenced request. */
export async function hasFencedRetryGeneration(db: IDatabase, flowId: string, epoch: number): Promise<boolean> {
  const exact = (column: string) => exactRecoveryColumn(db, column);
  const rows = await db.query(`SELECT event_id FROM flow_events WHERE ${exact('flow_id')} AND ${exact('event_type')}
    AND event_id LIKE ? LIMIT 1`, [flowId, RECOVERY_RETRY_EVENT, `cortex-retry-admitted:${epoch}:%`]);
  return rows.length > 0;
}

/** Detect the legacy tuple key by columns, not by the installation's index name. */
export async function hasUniqueRecoveryAttemptKey(tx: IDatabase): Promise<boolean> {
  type IndexPart = { index_name: string; column_name: string | null };
  const parts = tx.dbType === 'sqlite' ? await tx.query<IndexPart>(`SELECT idx.name AS index_name, part.name AS column_name
    FROM pragma_index_list('node_executions') idx JOIN pragma_index_info(idx.name) part WHERE idx."unique" = 1`)
    : await tx.query<IndexPart>(`SELECT INDEX_NAME AS index_name, COLUMN_NAME AS column_name FROM information_schema.STATISTICS
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND NON_UNIQUE = 0`, ['node_executions']);
  const indexes = new Map<string, (string | null)[]>();
  for (const { index_name, column_name } of parts) {
    const columns = indexes.get(index_name) ?? [];
    columns.push(column_name?.toLowerCase() ?? null);
    indexes.set(index_name, columns);
  }
  return [...indexes.values()].some(columns => columns.length === 3
    && ['flow_id', 'node_id', 'attempt'].every(column => columns.includes(column)));
}

/** This runs under the same parent lock as node writers, before the admission transaction commits. */
export async function insertRecoveryRetryReceipt(tx: IDatabase, identity: { flowId: string; workflowId: string },
  epoch: number, recovery: RecoveryRetryAdmission): Promise<void> {
  const exact = (column: string) => exactRecoveryColumn(tx, column);
  const idText = tx.dbType === 'sqlite' ? 'TEXT' : 'CHAR';
  const [baseline] = await tx.query<{ id: unknown }>(`SELECT CAST(MAX(id) AS ${idText}) AS id FROM node_executions
    WHERE flow_id = ? AND ${exact('flow_id')} AND ${exact('workflow_id')} AND ${exact('node_id')}`,
  [identity.flowId, identity.flowId, identity.workflowId, recovery.nodeId]);
  if (!validExecutionId(baseline?.id)) throw new Error('Recovery retry admission has no failed node execution baseline');
  const result = await tx.exec(`INSERT INTO flow_events
    (event_id, flow_id, workflow_id, node_id, event_type, time, data_json, gmt_create, gmt_modified)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, [recoveryRetryEventId(epoch, recovery.requestId), identity.flowId, identity.workflowId,
    recovery.nodeId, RECOVERY_RETRY_EVENT, Math.floor(Date.now() / 1000),
    JSON.stringify({ retryEpoch: epoch, requestId: recovery.requestId, priorNodeExecutionId: baseline.id }), tx.dialect.now(), tx.dialect.now()]);
  if (result.affectedRows !== 1) throw new Error('Recovery retry admission was not journaled');
}

function validExecutionId(value: unknown): value is string {
  return typeof value === 'string' && /^[1-9][0-9]{0,19}$/.test(value);
}

function recoveryReceiptBaseline(receipt: unknown, epoch: number, requestId: string): string | undefined {
  try {
    const data: unknown = typeof receipt === 'string' ? JSON.parse(receipt) : receipt;
    if (!data || typeof data !== 'object' || Array.isArray(data)) return;
    const { retryEpoch, requestId: admittedId, priorNodeExecutionId } = data as Record<string, unknown>;
    if (retryEpoch === epoch && admittedId === requestId && validExecutionId(priorNodeExecutionId)) return priorNodeExecutionId;
  } catch { /* Malformed or historical receipts are not proof. */ }
}

/** Old or malformed receipts never establish that the selected node ran. */
export function hasNewRecoveryExecution(receipt: unknown, nodeExecutionId: unknown, epoch: number, requestId: string): boolean {
  const baseline = recoveryReceiptBaseline(receipt, epoch, requestId);
  return baseline !== undefined && validExecutionId(nodeExecutionId) && BigInt(nodeExecutionId) > BigInt(baseline);
}
