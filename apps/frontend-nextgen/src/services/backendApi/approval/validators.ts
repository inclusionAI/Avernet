import type {
  ApprovalDetail, ApprovalInputSnapshot, ApprovalItem, ApprovalPage, ApprovalPeople,
  ApprovalPrincipal, ApprovalResolveResult, ApprovalSearchParams, ApprovalAction,
} from '@/domain/approvalWorkbench';
import {
  normalizeApprovalDate, normalizeApprovalDisplay, normalizeApprovalInput, normalizeApprovalStatus,
  parseApprovalSections,
} from '@/domain/approvalWorkbench';
import { parseApprovalJsonValue } from '@/domain/approvalWorkbench/resolve';
import {
  approvalArray, approvalBoolean, approvalEnum, approvalId,
  approvalRecord, approvalString, invalidApproval,
} from '@/domain/approvalWorkbench/validation';

const strings = (value: unknown, path: string) => approvalArray(value, path, (item, itemPath) => approvalString(item, itemPath));
const nullableString = (value: unknown, path: string) => value === null ? null : approvalString(value, path);
const nullableDate = (value: unknown, path: string) => value === null ? null : normalizeApprovalDate(value, path);

function people(record: Record<string, unknown>, path: string): ApprovalPeople {
  return {
    approverIds: strings(record.approverIds, `${path}.approverIds`),
    approverNames: strings(record.approverNames, `${path}.approverNames`),
    notificationIds: record.notificationIds === null ? null : strings(record.notificationIds, `${path}.notificationIds`),
    notificationNames: record.notificationNames === null ? null : strings(record.notificationNames, `${path}.notificationNames`),
  };
}

function snapshot(record: Record<string, unknown>, path: string): ApprovalInputSnapshot {
  return {
    paramsJson: normalizeApprovalInput(record.paramsJson, `${path}.paramsJson`),
    inputJson: normalizeApprovalInput(record.inputJson, `${path}.inputJson`),
    inputSnapshotAt: nullableDate(record.inputSnapshotAt, `${path}.inputSnapshotAt`),
  };
}

function common(record: Record<string, unknown>, path: string) {
  const status = normalizeApprovalStatus(record.status, `${path}.status`);
  const taskStatus = normalizeApprovalStatus(record.taskStatus, `${path}.taskStatus`);
  const canAct = approvalBoolean(record.canAct, `${path}.canAct`);
  if (status !== taskStatus) invalidApproval(path, 'status and taskStatus disagree');
  if (canAct && status !== 'pending') invalidApproval(path, 'terminal approval cannot be actionable');
  return {
    flowId: approvalString(record.flowId, `${path}.flowId`, true),
    nodeId: approvalString(record.nodeId, `${path}.nodeId`, true),
    workflowId: approvalString(record.workflowId, `${path}.workflowId`, true),
    workflowTitle: nullableString(record.workflowTitle, `${path}.workflowTitle`),
    message: nullableString(record.message, `${path}.message`),
    status, taskStatus, canAct,
    createdAt: normalizeApprovalDate(record.createdAt, `${path}.createdAt`),
    ...people(record, path), ...snapshot(record, path),
  };
}

function cursor(value: unknown, path: string): string | null {
  if (value === null) return null;
  const text = approvalString(value, path, true);
  if (text.length > 256 || text !== text.trim()) invalidApproval(path, 'invalid opaque cursor');
  return text;
}

/** /auth/me includes display/profile fields; only its exact identity and admin flag are observed.
 * It does not attest the separate approval resolver. Never derive rights from other role flags.
 */
export function parseApprovalAuthMe(value: unknown): ApprovalPrincipal {
  const record = approvalRecord(value, 'authMe');
  return {
    userId: approvalString(record.userId, 'authMe.userId', true),
    isAdmin: approvalBoolean(record.isAdmin, 'authMe.isAdmin'),
  };
}

export function parseApprovalItem(value: unknown, path = 'item'): ApprovalItem {
  const record = approvalRecord(value, path);
  return {
    ...common(record, path),
    cardId: approvalId(record.cardId, `${path}.cardId`),
    personalStatus: record.personalStatus === null ? null : normalizeApprovalStatus(record.personalStatus, `${path}.personalStatus`),
    actionability: approvalEnum(record.actionability, ['available', 'unknown', 'none'], `${path}.actionability`),
    approvalUrl: approvalString(record.approvalUrl, `${path}.approvalUrl`, true),
    ...(record.matchedApprovers === undefined ? {} : {
      matchedApprovers: approvalArray(record.matchedApprovers, `${path}.matchedApprovers`, (item, itemPath) => {
        const person = approvalRecord(item, itemPath);
        return { empId: approvalString(person.empId, `${itemPath}.empId`, true), personalStatus: normalizeApprovalStatus(person.personalStatus, `${itemPath}.personalStatus`) };
      }),
    }),
  };
}

/** Require role/scope acknowledgement; an old server must not silently return a different dataset. */
export function parseApprovalPage(value: unknown, params: ApprovalSearchParams): ApprovalPage {
  const record = approvalRecord(value, 'search');
  const role = approvalEnum(record.role, ['approver', 'notifier'], 'search.role');
  if (role !== (params.role ?? 'approver')) invalidApproval('search.role', 'server did not acknowledge the requested role');
  const scope = record.scope === undefined ? undefined : approvalEnum(record.scope, ['all'], 'search.scope');
  if (scope !== params.scope) invalidApproval('search.scope', 'server did not acknowledge the requested scope');
  const items = approvalArray(record.items, 'search.items', parseApprovalItem);
  if (items.length > (params.limit ?? 20)) invalidApproval('search.items', 'exceeds requested page size');
  const nextCursor = cursor(record.nextCursor, 'search.nextCursor');
  const page = approvalRecord(record.page, 'search.page');
  const returned = page.returned;
  const hasMore = approvalBoolean(page.hasMore, 'search.page.hasMore');
  const pageCursor = cursor(page.nextCursor, 'search.page.nextCursor');
  if (returned !== items.length || pageCursor !== nextCursor || hasMore !== (nextCursor !== null) || (hasMore && !items.length)) {
    invalidApproval('search.page', 'inconsistent cursor metadata');
  }
  if (nextCursor !== null && nextCursor === params.cursor) invalidApproval('search.nextCursor', 'cursor did not advance');
  return { role, ...(scope === undefined ? {} : { scope }), items, nextCursor, page: { returned: items.length, hasMore, nextCursor } };
}

export function parseApprovalDetail(value: unknown, expectedId: number): ApprovalDetail {
  const record = approvalRecord(value, 'detail');
  const id = approvalId(record.id, 'detail.id');
  if (id !== expectedId) invalidApproval('detail.id', 'does not match requested approval');
  const result: ApprovalDetail = {
    ...common(record, 'detail'), id,
    approvalType: nullableString(record.approvalType, 'detail.approvalType'),
    cardFields: approvalArray(record.cardFields, 'detail.cardFields', (item, path) => {
      const field = approvalRecord(item, path);
      return { label: approvalString(field.label, `${path}.label`), value: approvalString(field.value, `${path}.value`) };
    }),
    approvalPolicy: approvalString(record.approvalPolicy, 'detail.approvalPolicy', true),
    approvedBy: strings(record.approvedBy, 'detail.approvedBy'), rejectedBy: strings(record.rejectedBy, 'detail.rejectedBy'),
    deliveryMode: approvalString(record.deliveryMode, 'detail.deliveryMode', true),
    resolvedAt: nullableDate(record.resolvedAt, 'detail.resolvedAt'),
    comment: nullableString(record.comment, 'detail.comment'), runStatus: nullableString(record.runStatus, 'detail.runStatus'),
  };
  if (record.sections !== undefined) result.sections = parseApprovalSections(record.sections);
  if (record.display !== undefined) result.display = normalizeApprovalDisplay(record.display);
  if (record.note !== undefined) result.note = nullableString(record.note, 'detail.note');
  if (record.detail !== undefined) result.detail = parseApprovalJsonValue(approvalRecord(record.detail, 'detail.detail')) as ApprovalDetail['detail'];
  if (record.isApprover !== undefined) result.isApprover = approvalBoolean(record.isApprover, 'detail.isApprover');
  return result;
}

export function parseApprovalResolveResult(value: unknown, submittedAction: ApprovalAction): ApprovalResolveResult {
  const record = approvalRecord(value, 'resolveResult');
  if (record.ok !== true) invalidApproval('resolveResult.ok', 'approval write was not confirmed');
  // The legacy session route may omit action. A known submitted vote is not a guessed task status.
  const action = record.action === undefined ? submittedAction : approvalEnum(record.action, ['approve', 'reject'], 'resolveResult.action');
  if (action !== submittedAction) invalidApproval('resolveResult.action', 'does not match submitted vote');
  if (record.error !== undefined) invalidApproval('resolveResult.error', 'approval write returned an error');
  return {
    ok: true, action, status: normalizeApprovalStatus(record.status, 'resolveResult.status'),
    approvedBy: strings(record.approvedBy, 'resolveResult.approvedBy'), rejectedBy: strings(record.rejectedBy, 'resolveResult.rejectedBy'),
    ...(record.comment === undefined ? {} : { comment: nullableString(record.comment, 'resolveResult.comment') }),
  };
}
