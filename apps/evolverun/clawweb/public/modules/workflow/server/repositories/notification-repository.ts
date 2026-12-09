import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import {
  type CreateNotification, type NotificationDelivery, type NotificationOutcome, type NotificationReceipt,
  type WorkflowNotification, WorkflowNotificationError, isNotificationAttempt, isNotificationHash,
  notificationConflict, notificationIdentifier, notificationIdFor, notificationNotFound, notificationTargetKey,
  validateCreateNotification, validateNotificationReceipt, validateNotificationSnapshot,
} from '../contracts/notifications.js';

type NotificationRow = {
  notification_id: string; flow_id: string; node_id: string; workflow_id: string; snapshot_json: string; created_at: number;
};
type DeliveryRow = {
  target_key: string; target_type: 'user' | 'group'; target_id: string; target_name: string;
  status: NotificationDelivery['status']; attempt_id: string | null; receipt_json: string | null; updated_at: number;
};
const invalid = () => new WorkflowNotificationError(400, 'INVALID_NOTIFICATION', 'Invalid notification request');
const unavailable = () => new WorkflowNotificationError(503, 'NOTIFICATIONS_UNAVAILABLE', 'Notification persistence unavailable');
const lock = (db: IDatabase): string => db.dbType === 'mysql' || db.dbType === 'zdas' ? ' FOR UPDATE' : '';
const checkId = (id: unknown): void => { if (!isNotificationHash(id)) throw invalid(); };

/** Shared API/direct semantics. No sender, credentials, provider bodies or retry loop lives here. */
export class NotificationRepository {
  constructor(private readonly db: IDatabase, private readonly now: () => number = Date.now) {}

  private ready(): void { if (!this.db || this.db.dbType === 'noop') throw unavailable(); }
  private async row(db: IDatabase, id: string, locked = false): Promise<NotificationRow | undefined> {
    return (await db.query<NotificationRow>(`SELECT notification_id, flow_id, node_id, workflow_id, snapshot_json, created_at
      FROM workflow_notifications WHERE notification_id = ?${locked ? lock(db) : ''}`, [id]))[0];
  }
  private async dto(db: IDatabase, row: NotificationRow): Promise<WorkflowNotification> {
    const millis = (value: unknown) => Number.isSafeInteger(Number(value)) && Number(value) >= 0;
    if (row.notification_id !== notificationIdFor(notificationIdentifier(row.flow_id), notificationIdentifier(row.node_id))
      || !millis(row.created_at)) throw unavailable();
    notificationIdentifier(row.workflow_id);
    const snapshot = validateNotificationSnapshot(JSON.parse(row.snapshot_json));
    const rows = await db.query<DeliveryRow>(`SELECT target_key, target_type, target_id, target_name, status,
      attempt_id, receipt_json, updated_at FROM notification_deliveries WHERE notification_id = ? ORDER BY target_key`, [row.notification_id]);
    if (rows.length !== snapshot.recipients.length) throw unavailable();
    const byKey = new Map(rows.map(item => [item.target_key, item]));
    const deliveries = snapshot.recipients.map(target => {
      const key = notificationTargetKey(target.targetType, target.targetId), item = byKey.get(key);
      if (!item || item.target_type !== target.targetType || item.target_id !== target.targetId || item.target_name !== target.name
        || !['pending', 'sending', 'accepted', 'partial', 'rejected', 'unknown'].includes(item.status)
        || !millis(item.updated_at)) throw unavailable();
      if (item.status === 'pending' ? item.attempt_id != null || item.receipt_json != null
        : !isNotificationAttempt(item.attempt_id) || (item.status === 'sending' ? item.receipt_json != null : item.receipt_json == null)) throw unavailable();
      return {
        targetKey: key, targetType: item.target_type, targetId: item.target_id, targetName: item.target_name, status: item.status,
        ...(item.attempt_id ? { attemptId: item.attempt_id } : {}),
        ...(item.receipt_json ? { receipt: validateNotificationReceipt(JSON.parse(item.receipt_json), item.status, item.attempt_id) } : {}),
        updatedAt: Number(item.updated_at),
      };
    });
    return { notificationId: row.notification_id, flowId: row.flow_id, nodeId: row.node_id, workflowId: row.workflow_id,
      snapshot, createdAt: Number(row.created_at), deliveries };
  }
  async findById(id: string): Promise<WorkflowNotification | null> {
    this.ready(); checkId(id);
    const row = await this.row(this.db, id);
    return row ? this.dto(this.db, row) : null;
  }
  async listByFlowId(flowId: string): Promise<WorkflowNotification[]> {
    this.ready(); notificationIdentifier(flowId);
    const rows = await this.db.query<NotificationRow>(`SELECT notification_id, flow_id, node_id, workflow_id, snapshot_json, created_at
      FROM workflow_notifications WHERE flow_id = ? ORDER BY created_at, notification_id LIMIT 1001`, [flowId]);
    if (rows.length > 1000) throw unavailable();
    return Promise.all(rows.map(row => this.dto(this.db, row)));
  }
  async create(input: CreateNotification): Promise<WorkflowNotification> {
    this.ready();
    const value = validateCreateNotification(input), serialized = JSON.stringify(value.snapshot);
    return this.db.transaction(async db => {
      // Serializes simultaneous create requests for a run, including the absent-row case.
      const flow = (await db.query<{ workflow_id: string }>(`SELECT workflow_id FROM flow_runs WHERE flow_id = ?${lock(db)}`, [value.flowId]))[0];
      if (!flow) throw notificationNotFound();
      if (flow.workflow_id !== value.workflowId) throw notificationConflict();
      const existing = await this.row(db, value.notificationId, true);
      if (existing) {
        if (existing.flow_id !== value.flowId || existing.node_id !== value.nodeId || existing.workflow_id !== value.workflowId
          || JSON.stringify(validateNotificationSnapshot(JSON.parse(existing.snapshot_json))) !== serialized) throw notificationConflict();
        return this.dto(db, existing);
      }
      const timestamp = this.now();
      const inserted = await db.exec(`INSERT INTO workflow_notifications
        (notification_id, flow_id, node_id, workflow_id, snapshot_json, created_at) VALUES (?, ?, ?, ?, ?, ?)`,
      [value.notificationId, value.flowId, value.nodeId, value.workflowId, serialized, timestamp]);
      if (inserted.affectedRows !== 1) throw unavailable();
      for (const target of value.snapshot.recipients) {
        const result = await db.exec(`INSERT INTO notification_deliveries
          (notification_id, target_key, target_type, target_id, target_name, status, updated_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)`,
        [value.notificationId, notificationTargetKey(target.targetType, target.targetId), target.targetType, target.targetId, target.name, timestamp]);
        if (result.affectedRows !== 1) throw unavailable();
      }
      return this.dto(db, { notification_id: value.notificationId, flow_id: value.flowId, node_id: value.nodeId,
        workflow_id: value.workflowId, snapshot_json: serialized, created_at: timestamp });
    });
  }
  async claim(id: string, targetKey: string, attemptId: string): Promise<{ claimed: boolean; notification: WorkflowNotification }> {
    this.ready(); checkId(id); checkId(targetKey);
    if (!isNotificationAttempt(attemptId)) throw invalid();
    return this.db.transaction(async db => {
      const row = await this.row(db, id, true);
      if (!row) throw notificationNotFound();
      const before = await this.dto(db, row);
      if (!before.deliveries.some(item => item.targetKey === targetKey)) throw notificationNotFound();
      const result = await db.exec(`UPDATE notification_deliveries SET status = 'sending', attempt_id = ?, updated_at = ?
        WHERE notification_id = ? AND target_key = ? AND status = 'pending' AND attempt_id IS NULL`, [attemptId, this.now(), id, targetKey]);
      // Replayed HTTP requests (even the same attempt) never authorize another send.
      return { claimed: result.affectedRows === 1, notification: await this.dto(db, row) };
    });
  }
  async receipt(id: string, targetKey: string, attemptId: string, status: NotificationOutcome, receipt: NotificationReceipt): Promise<WorkflowNotification> {
    this.ready(); checkId(id); checkId(targetKey);
    const safe = validateNotificationReceipt(receipt, status, attemptId), serialized = JSON.stringify(safe);
    return this.db.transaction(async db => {
      const row = await this.row(db, id, true);
      if (!row) throw notificationNotFound();
      const before = await this.dto(db, row), delivery = before.deliveries.find(item => item.targetKey === targetKey);
      if (!delivery) throw notificationNotFound();
      if (delivery.attemptId !== attemptId) throw notificationConflict();
      if (delivery.status !== 'sending') {
        if (delivery.status === status && JSON.stringify(delivery.receipt) === serialized) return before;
        throw notificationConflict();
      }
      const result = await db.exec(`UPDATE notification_deliveries SET status = ?, receipt_json = ?, updated_at = ?
        WHERE notification_id = ? AND target_key = ? AND status = 'sending' AND attempt_id = ?`,
      [status, serialized, this.now(), id, targetKey, attemptId]);
      if (result.affectedRows !== 1) throw notificationConflict();
      return this.dto(db, row);
    });
  }
}
