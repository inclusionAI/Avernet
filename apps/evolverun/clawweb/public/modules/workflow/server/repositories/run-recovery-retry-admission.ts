import type { IDatabase } from '@avernet/clawweb-shared/server/db';

export type RecoveryRetryAdmission = Readonly<{ requestId: string; nodeId: string }>;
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

export function exactRecoveryColumn(db: IDatabase, column: string): string {
  return db.dialect.driver === 'mysql2' ? `BINARY ${column} = BINARY ?` : `${column} COLLATE BINARY = ?`;
}

export async function findRecoveryRetryReceipt(tx: IDatabase, identity: { flowId: string; workflowId: string },
  epoch: number, recovery: RecoveryRetryAdmission): Promise<boolean> {
  const exact = (column: string) => exactRecoveryColumn(tx, column);
  const rows = await tx.query(`SELECT event_id FROM flow_events WHERE ${exact('flow_id')} AND ${exact('workflow_id')}
    AND ${exact('node_id')} AND ${exact('event_type')} AND ${exact('event_id')} LIMIT 1`,
  [identity.flowId, identity.workflowId, recovery.nodeId, RECOVERY_RETRY_EVENT, recoveryRetryEventId(epoch, recovery.requestId)]);
  return rows.length > 0;
}

/** A legacy command cannot borrow a generation already admitted for a different, fenced request. */
export async function hasFencedRetryGeneration(db: IDatabase, flowId: string, epoch: number): Promise<boolean> {
  const exact = (column: string) => exactRecoveryColumn(db, column);
  const rows = await db.query(`SELECT event_id FROM flow_events WHERE ${exact('flow_id')} AND ${exact('event_type')}
    AND event_id LIKE ? LIMIT 1`, [flowId, RECOVERY_RETRY_EVENT, `cortex-retry-admitted:${epoch}:%`]);
  return rows.length > 0;
}

export async function insertRecoveryRetryReceipt(tx: IDatabase, identity: { flowId: string; workflowId: string },
  epoch: number, recovery: RecoveryRetryAdmission): Promise<void> {
  const result = await tx.exec(`INSERT INTO flow_events
    (event_id, flow_id, workflow_id, node_id, event_type, time, data_json, gmt_create, gmt_modified)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`, [recoveryRetryEventId(epoch, recovery.requestId), identity.flowId, identity.workflowId,
    recovery.nodeId, RECOVERY_RETRY_EVENT, Math.floor(Date.now() / 1000),
    JSON.stringify({ retryEpoch: epoch, requestId: recovery.requestId }), tx.dialect.now(), tx.dialect.now()]);
  if (result.affectedRows !== 1) throw new Error('Recovery retry admission was not journaled');
}
