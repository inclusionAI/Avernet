import type { ApprovalJsonValue, ApprovalResolvePayload } from './types';
import { approvalEnum, approvalExactKeys, approvalRecord, approvalString, approvalUtf8Bytes, invalidApproval } from './validation';

export const APPROVAL_COMMENT_MAX_BYTES = 10000;
export const APPROVAL_DETAIL_MAX_BYTES = 64000;

/** Reject non-JSON values rather than silently losing them in JSON.stringify. */
export function parseApprovalJsonValue(value: unknown, path = 'detail', ancestors = new Set<object>(), depth = 0): ApprovalJsonValue {
  if (depth > 64) return invalidApproval(path, 'JSON nesting exceeds 64');
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (!value || typeof value !== 'object' || ancestors.has(value)) return invalidApproval(path, 'expected acyclic JSON value');
  ancestors.add(value);
  try {
    if (Array.isArray(value)) return Array.from(value, (item, index) => parseApprovalJsonValue(item, `${path}[${index}]`, ancestors, depth + 1));
    const record = approvalRecord(value, path);
    return Object.fromEntries(Object.entries(record).map(([key, item]) => [key, parseApprovalJsonValue(item, `${path}.${key}`, ancestors, depth + 1)]));
  } finally {
    ancestors.delete(value);
  }
}

export function normalizeApprovalResolvePayload(value: ApprovalResolvePayload): ApprovalResolvePayload {
  const record = approvalRecord(value, 'resolve');
  approvalExactKeys(record, ['action', 'comment', 'detail'], 'resolve');
  const payload: ApprovalResolvePayload = { action: approvalEnum(record.action, ['approve', 'reject'], 'action') };
  if (record.comment !== undefined) {
    const comment = approvalString(record.comment, 'comment');
    if (approvalUtf8Bytes(comment) > APPROVAL_COMMENT_MAX_BYTES) invalidApproval('comment', 'maximum 10000 UTF-8 bytes');
    payload.comment = comment;
  }
  if (record.detail !== undefined) {
    const detail = approvalRecord(record.detail, 'detail');
    const validated = parseApprovalJsonValue(detail) as Record<string, ApprovalJsonValue>;
    if (approvalUtf8Bytes(JSON.stringify(validated)) > APPROVAL_DETAIL_MAX_BYTES) invalidApproval('detail', 'maximum 64000 serialized UTF-8 bytes');
    payload.detail = validated;
  }
  return payload;
}
