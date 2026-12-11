import { section } from './sections';
import type {
  ResolveWorkflowApprovalInput,
  WorkflowApprovalAction,
  WorkflowApprovalDetail,
  WorkflowApprovalDisplay,
  WorkflowApprovalField,
  WorkflowApprovalOpinion,
  WorkflowApprovalResolution,
} from './types';
import {
  approvalCardId,
  boolean,
  enumeration,
  identifier,
  invalid,
  jsonRecord,
  list,
  nullableText,
  record,
  text,
  timestamp,
  uniqueIds,
} from './validation';

function display(value: unknown): WorkflowApprovalDisplay {
  const raw = record(value, 'display');
  const result: WorkflowApprovalDisplay = {};
  // Same whitelist and length limit as workflow/shared/approval-display.ts.
  for (const key of [
    'title',
    'subtitle',
    'confirmLabel',
    'rejectLabel',
    'notePlaceholder',
    'pendingText',
    'approvedText',
    'rejectedText',
    'footer',
  ] as const) {
    if (raw[key] === undefined) continue;
    const value = text(raw[key], `display.${key}`);
    if (value.length > 1000) return invalid(`display.${key}`);
    result[key] = value;
  }
  return result;
}

function cardField(value: unknown, path: string): WorkflowApprovalField {
  const raw = record(value, path);
  // The server already converts supported legacy number/boolean values to strings.
  return { label: text(raw.label, `${path}.label`), value: text(raw.value, `${path}.value`) };
}

export function parseWorkflowApproval(value: unknown, expectedId: number): WorkflowApprovalDetail {
  const raw = record(value, 'response');
  if (typeof raw.id !== 'number') return invalid('id');
  const id = approvalCardId(raw.id);
  if (id !== expectedId) return invalid('id');
  const message = nullableText(raw.message, 'message');
  const workflowTitle = nullableText(raw.workflowTitle, 'workflowTitle');
  const cardFields = list(raw.cardFields, 'cardFields', cardField);
  const approverIds = list(raw.approverIds, 'approverIds', identifier);
  const approverNames = list(raw.approverNames, 'approverNames', text);
  const approvalPolicy = enumeration(raw.approvalPolicy, ['any', 'all', 'majority'] as const, 'approvalPolicy');
  const approvedBy = list(raw.approvedBy, 'approvedBy', identifier);
  const rejectedBy = list(raw.rejectedBy, 'rejectedBy', identifier);
  const customDisplay = raw.display === undefined ? undefined : display(raw.display);
  return {
    id,
    flowId: identifier(raw.flowId, 'flowId'),
    nodeId: identifier(raw.nodeId, 'nodeId'),
    workflowId: identifier(raw.workflowId, 'workflowId'),
    workflowTitle,
    approvalType: nullableText(raw.approvalType, 'approvalType'),
    message,
    cardFields,
    ...(raw.sections === undefined
      ? {}
      : {
          sections: uniqueIds(list(raw.sections, 'sections', section), (item) => item.id, 'sections'),
        }),
    ...(customDisplay === undefined ? {} : { display: customDisplay }),
    approverIds,
    approverNames,
    approvalPolicy,
    approvedBy,
    rejectedBy,
    status: enumeration(raw.status, ['pending', 'approved', 'rejected'] as const, 'status'),
    deliveryMode: identifier(raw.deliveryMode, 'deliveryMode'),
    createdAt: timestamp(raw.createdAt, 'createdAt'),
    resolvedAt: raw.resolvedAt === null ? null : timestamp(raw.resolvedAt, 'resolvedAt'),
    isApprover: boolean(raw.isApprover, 'isApprover'),
    ...(raw.comment === undefined ? {} : { comment: nullableText(raw.comment, 'comment') }),
    ...(raw.note === undefined ? {} : { note: nullableText(raw.note, 'note') }),
    ...(raw.detail === undefined ? {} : { detail: jsonRecord(raw.detail, 'detail') }),
    title: customDisplay?.title ?? (message || workflowTitle || '审批请求'),
    fields: cardFields,
    approvers: approverIds.map((id, index) => ({ id, name: approverNames[index] || id })),
    policy: approvalPolicy,
    // comment/note/detail are card-level data, not reliable per-person attribution.
    opinions: [
      ...approvedBy.map((userId): WorkflowApprovalOpinion => ({ userId, action: 'approve' })),
      ...rejectedBy.map((userId): WorkflowApprovalOpinion => ({ userId, action: 'reject' })),
    ],
  };
}

export function parseResolveInput(value: unknown): ResolveWorkflowApprovalInput {
  const raw = record(value, 'input');
  return {
    action: enumeration(raw.action, ['approve', 'reject'] as const, 'action'),
    ...(raw.comment === undefined ? {} : { comment: text(raw.comment, 'comment') }),
    ...(raw.detail === undefined ? {} : { detail: jsonRecord(raw.detail, 'detail') }),
  };
}

export function parseWorkflowApprovalResolution(
  value: unknown,
  action: WorkflowApprovalAction,
): WorkflowApprovalResolution {
  const raw = record(value, 'response');
  if (raw.ok !== true) return invalid('ok');
  if (raw.action !== action) return invalid('action');
  return {
    ok: true,
    action,
    status: enumeration(raw.status, ['pending', 'approved', 'rejected'] as const, 'status'),
    approvedBy: list(raw.approvedBy, 'approvedBy', identifier),
    rejectedBy: list(raw.rejectedBy, 'rejectedBy', identifier),
    comment: nullableText(raw.comment, 'comment'),
  };
}
