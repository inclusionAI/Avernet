import type { ApprovalCardCreate } from '../repositories/approval-card-repository.js';
import type { AuthorizeRetryNodeDispatch } from './audited-retry-node.js';

export type ApprovalAttempt = AuthorizeRetryNodeDispatch & { correlationKey: string; providerNamespace: string };
export type AuditedApprovalCardCreate = Required<Omit<ApprovalCardCreate, 'flowId' | 'nodeId' | 'workflowId' | 'deliveryMode'>>;
export type AuditedApprovalDecision = Readonly<{ status: 'approved' | 'rejected'; resolvedAt: number; reviewer: string; comment: string | null }>;
export type AuditedApprovalStatus = Readonly<{
  flowId: string; retryId: string; retryEpoch: number; executionId: string; nodeId: string; attempt: number;
  correlationKey: string; providerNamespace: string; cardId: number; createdAt: number;
}> & (Readonly<{ status: 'pending'; resolvedAt: null; reviewer: null; comment: null }>
  | AuditedApprovalDecision);
export interface AuditedRetryApprovalExecution {
  approvalCard(input: ApprovalAttempt, card?: AuditedApprovalCardCreate): Promise<AuditedApprovalStatus | null>;
}

export type PinnedAuditedApprovalAuthorization = Readonly<{
  approverIds: readonly string[];
  approvalPolicy: 'any' | 'all';
}>;

const record = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const isUtf8String = (value: unknown, max: number): value is string => typeof value === 'string'
  && Buffer.byteLength(value) <= max && Buffer.from(value).toString() === value && !value.includes('\0');
const isPersonField = (value: unknown): value is string =>
  isUtf8String(value, 256) && !!value && !value.includes(',') && value.trim() === value;
const approvalIdentity = (id: string) => id.replace(/^0+/, '') || '0';
const uniqueApproverIds = (ids: readonly string[]) => new Set(ids.map(approvalIdentity)).size === ids.length;

/** Accept only approver identities carried literally by an independently pinned approval node.
 * Dynamic identity resolution requires its own authoritative evidence, never the card DTO. */
export function readPinnedAuditedApprovalAuthorization(node: unknown, nodeId?: string): PinnedAuditedApprovalAuthorization | null {
  if (!record(node) || (nodeId !== undefined && node.id !== nodeId) || !record(node.executor)) return null;
  const { type, approvalType, delivery, approvers, approvalPolicy = 'any' } = node.executor;
  if (type !== 'approval' || approvalType !== 'HUMAN_CONFIRM' || !record(delivery) || !record(delivery.private)
    || delivery.private.primary !== 'card-web' || (approvalPolicy !== 'any' && approvalPolicy !== 'all')
    || !Array.isArray(approvers) || approvers.length < 1 || approvers.length > 100) return null;
  const approverIds: string[] = [];
  for (const approver of approvers) {
    if (!record(approver)) return null;
    const id = approver.empId ?? approver.no;
    if (!isPersonField(id) || /[{}]/.test(id)) return null;
    approverIds.push(id);
  }
  // Either side's voter list may need to persist the entire roster in VARCHAR(4000).
  if (!uniqueApproverIds(approverIds) || Array.from(approverIds.join(',')).length > 4000) return null;
  return { approverIds, approvalPolicy };
}

export function matchesPinnedAuditedApprovalAuthorization(pinned: PinnedAuditedApprovalAuthorization,
  approverIds: readonly string[], approvalPolicy: string): boolean {
  return approvalPolicy === pinned.approvalPolicy && approverIds.length === pinned.approverIds.length
    && pinned.approverIds.every((id, index) => id === approverIds[index]);
}

export function isAuditedApprovalCardCreate(input: unknown): input is AuditedApprovalCardCreate {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return false;
  const body = input as Record<string, unknown>;
  const strings = ['workflowTitle', 'approvalType', 'message'];
  const people = ['approverIds', 'approverNames', 'notificationIds', 'notificationNames'];
  const allowed = [...strings, ...people, 'cardFields', 'approvalPolicy'];
  if (Object.keys(body).some(field => !allowed.includes(field))
    || body.approvalType !== 'HUMAN_CONFIRM' || strings.some(field => !isUtf8String(body[field], field === 'message' ? 4000 : 255))
    || people.some(field => (!Array.isArray(body[field]) || body[field].length > 100
      || !(body[field] as unknown[]).every(isPersonField)))
    || !Array.isArray(body.approverIds) || !body.approverIds.length || !Array.isArray(body.notificationIds) || !body.notificationIds.length
    || !uniqueApproverIds(body.approverIds) || new Set(body.notificationIds.map(id => /^\d{1,5}$/.test(id) ? id.padStart(6, '0') : id)).size !== body.notificationIds.length
    || (body.approverNames as unknown[]).length !== body.approverIds.length
    || (body.notificationNames as unknown[]).length !== body.notificationIds.length
    || (body.approvalPolicy !== 'any' && body.approvalPolicy !== 'all')) return false;
  const encoded = JSON.stringify(body.cardFields);
  return isUtf8String(encoded, 32768) && typeof body.cardFields === 'object' && body.cardFields !== null;
}

/** Audited votes are only accepted if their existing Mind result can be stored as a node completion. */
export const INVALID_AUDITED_APPROVAL_OUTPUT = 'invalid_audited_approval_output';
const completionJsonMaxBytes = 65_535;

export function auditedApprovalResult({ status, reviewer, resolvedAt, comment }: AuditedApprovalDecision) {
  if (!Number.isSafeInteger(resolvedAt) || resolvedAt < 1 || resolvedAt > 253_402_300_799
    || (comment !== null && (typeof comment !== 'string' || comment.includes('\0') || Buffer.from(comment).toString() !== comment))) return null;
  const approved = status === 'approved';
  let detail: unknown;
  let note: unknown = comment || (approved ? `审批通过 (${reviewer})` : `审批驳回 (${reviewer})`);
  if (comment) {
    try {
      const parsed = JSON.parse(comment);
      if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
        detail = parsed.detail;
        note = parsed.note ?? comment;
      }
    } catch { /* plain text */ }
  }
  const result = { approved, reviewer, reviewTime: new Date(resolvedAt * 1000).toISOString(), source: 'card-web',
    ...(comment && { comment }), note, ...(detail ? { detail } : {}) };
  try {
    // Compare to the JSON Mind can actually send, including JSON normalization
    // of values such as -0 and numeric overflow embedded in a plain comment.
    const encoded = JSON.stringify(result);
    return Buffer.byteLength(encoded) <= completionJsonMaxBytes ? JSON.parse(encoded) as typeof result : null;
  } catch { return null; }
}
