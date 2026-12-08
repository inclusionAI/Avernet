import { createHash } from 'node:crypto';

/** Frozen business content, distinct from approval state and delivery audit logs. */
export type NotificationTarget = { targetType: 'user' | 'group'; targetId: string; name: string };
export type NotificationSnapshot = {
  schemaVersion: 1; title: string; summary?: string;
  fields?: { label: string; value: string }[]; content?: string;
  recipients: NotificationTarget[];
};
export type NotificationOutcome = 'accepted' | 'partial' | 'rejected' | 'unknown';
export type NotificationDeliveryStatus = 'pending' | 'sending' | NotificationOutcome;
export type NotificationReceipt = {
  outcome: NotificationOutcome; attemptId: string;
  httpStatus?: number; processQueryKey?: string; errorKind?: string;
};
export type NotificationDelivery = {
  targetKey: string; targetType: 'user' | 'group'; targetId: string; targetName: string;
  status: NotificationDeliveryStatus; attemptId?: string; receipt?: NotificationReceipt; updatedAt: number;
};
export type WorkflowNotification = {
  notificationId: string; flowId: string; nodeId: string; workflowId: string;
  snapshot: NotificationSnapshot; createdAt: number; deliveries: NotificationDelivery[];
};
export type CreateNotification = {
  notificationId: string; flowId: string; nodeId: string; workflowId: string; snapshot: NotificationSnapshot;
};
export class WorkflowNotificationError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}
const invalid = () => new WorkflowNotificationError(400, 'INVALID_NOTIFICATION', 'Invalid notification request');
export const notificationConflict = () => new WorkflowNotificationError(409, 'NOTIFICATION_CONFLICT', 'Notification state or immutable snapshot conflicts');
export const notificationNotFound = () => new WorkflowNotificationError(404, 'NOT_FOUND', 'Notification not found');
export const notificationHash = (value: string): string => createHash('sha256').update(value, 'utf8').digest('hex');
export const notificationIdFor = (flowId: string, nodeId: string): string => notificationHash(`${flowId}\0${nodeId}`);
/** Target IDs are opaque/case-sensitive. Trim only; never coerce employee IDs to numbers. */
export const normalizeNotificationTargetId = (value: string): string => value.trim();
export const notificationTargetKey = (type: NotificationTarget['targetType'], id: string): string => notificationHash(`${type}\0${normalizeNotificationTargetId(id)}`);
export const isNotificationHash = (value: unknown): value is string => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
export const isNotificationAttempt = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9._:-]{1,64}$/.test(value);

export function notificationObject(value: unknown, allowed: readonly string[]): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)
    || ![Object.prototype, null].includes(Object.getPrototypeOf(value))
    || Object.keys(value).some(key => !allowed.includes(key))) throw invalid();
  return value as Record<string, unknown>;
}
function text(value: unknown, max: number, required = false): string {
  if (typeof value !== 'string' || [...value].length > max || (required && !value.trim())
    || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(value)) throw invalid();
  return value;
}
export function notificationIdentifier(value: unknown): string {
  const id = text(value, 255, true);
  if (id !== id.trim() || /\s/.test(id)) throw invalid();
  return id;
}
export function validateNotificationSnapshot(value: unknown): NotificationSnapshot {
  const raw = notificationObject(value, ['schemaVersion', 'title', 'summary', 'fields', 'content', 'recipients']);
  if (raw.schemaVersion !== 1 || !Array.isArray(raw.recipients) || !raw.recipients.length || raw.recipients.length > 100) throw invalid();
  const seen = new Set<string>();
  const recipients = raw.recipients.map(item => {
    const target = notificationObject(item, ['targetType', 'targetId', 'name']);
    if (target.targetType !== 'user' && target.targetType !== 'group') throw invalid();
    const targetId = notificationIdentifier(target.targetId);
    const key = notificationTargetKey(target.targetType, targetId);
    if (seen.has(key)) throw invalid();
    seen.add(key);
    return { targetType: target.targetType, targetId, name: text(target.name, 255, true) } as NotificationTarget;
  });
  const snapshot: NotificationSnapshot = { schemaVersion: 1, title: text(raw.title, 255, true), recipients };
  if (Object.hasOwn(raw, 'summary')) snapshot.summary = text(raw.summary, 2000);
  if (Object.hasOwn(raw, 'content')) snapshot.content = text(raw.content, 32_000);
  if (Object.hasOwn(raw, 'fields')) {
    if (!Array.isArray(raw.fields) || raw.fields.length > 50) throw invalid();
    snapshot.fields = raw.fields.map(item => {
      const field = notificationObject(item, ['label', 'value']);
      return { label: text(field.label, 255, true), value: text(field.value, 4000) };
    });
  }
  if (Buffer.byteLength(JSON.stringify(snapshot), 'utf8') > 64_000) throw invalid();
  return snapshot;
}
export function validateCreateNotification(value: CreateNotification): CreateNotification {
  const raw = notificationObject(value, ['notificationId', 'flowId', 'nodeId', 'workflowId', 'snapshot']);
  const flowId = notificationIdentifier(raw.flowId), nodeId = notificationIdentifier(raw.nodeId);
  const workflowId = notificationIdentifier(raw.workflowId);
  if (!isNotificationHash(raw.notificationId) || raw.notificationId !== notificationIdFor(flowId, nodeId)) throw invalid();
  return { notificationId: raw.notificationId, flowId, nodeId, workflowId, snapshot: validateNotificationSnapshot(raw.snapshot) };
}
const outcomes = new Set(['accepted', 'partial', 'rejected', 'unknown']);
export const isNotificationOutcome = (value: unknown): value is NotificationOutcome => typeof value === 'string' && outcomes.has(value);
const errorKinds = new Set(['credentials_failed', 'token_failed', 'send_failed', 'query_failed', 'response_decode_failed',
  'timeout', 'aborted', 'credentials_unavailable', 'preflight_failed', 'invalid_response', 'network_error', 'http_error', 'business_rejected',
  'cancelled_before_send', 'cancelled', 'transport_unconfirmed']);
/** Reject unknown receipt keys rather than persisting raw provider bodies/errors or credentials. */
export function validateNotificationReceipt(value: unknown, status: unknown, attemptId: unknown): NotificationReceipt {
  const raw = notificationObject(value, ['outcome', 'attemptId', 'httpStatus', 'processQueryKey', 'errorKind']);
  if (!isNotificationOutcome(status) || !isNotificationAttempt(attemptId) || raw.outcome !== status || raw.attemptId !== attemptId) throw invalid();
  const receipt: NotificationReceipt = { outcome: status, attemptId };
  if (Object.hasOwn(raw, 'httpStatus')) {
    if (!Number.isInteger(raw.httpStatus) || Number(raw.httpStatus) < 100 || Number(raw.httpStatus) > 599) throw invalid();
    receipt.httpStatus = raw.httpStatus as number;
  }
  if (Object.hasOwn(raw, 'processQueryKey')) {
    if (typeof raw.processQueryKey !== 'string' || !/^[A-Za-z0-9_.:/+=@-]{1,512}$/.test(raw.processQueryKey)) throw invalid();
    receipt.processQueryKey = raw.processQueryKey;
  }
  if (Object.hasOwn(raw, 'errorKind')) {
    if (typeof raw.errorKind !== 'string' || !errorKinds.has(raw.errorKind)) throw invalid();
    receipt.errorKind = raw.errorKind;
  }
  return receipt;
}
