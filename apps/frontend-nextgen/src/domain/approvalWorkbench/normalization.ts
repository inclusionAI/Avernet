import type { ApprovalDisplay, ApprovalSearchParams, ApprovalStatus } from './types';
import { approvalEnum, approvalExactKeys, approvalRecord, approvalString, invalidApproval } from './validation';

export function normalizeApprovalStatus(value: unknown, path = 'status'): ApprovalStatus {
  return approvalEnum(value, ['pending', 'approved', 'rejected'], path);
}

/** Accept Unix seconds or ISO timestamps with an explicit timezone; never guess milliseconds. */
export function normalizeApprovalDate(value: unknown, path = 'date'): number {
  let seconds: number;
  if (typeof value === 'number') seconds = value;
  else if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) {
    const [year, month, day] = value.slice(0, 10).split('-').map(Number);
    const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
    if (month < 1 || month > 12 || day < 1 || day > days) return invalidApproval(path, 'invalid calendar date');
    seconds = Date.parse(value) / 1000;
  } else return invalidApproval(path, 'expected Unix seconds or timezone-qualified ISO timestamp');
  // Upper bound disambiguates contemporary millisecond timestamps from seconds.
  if (!Number.isFinite(seconds) || seconds < 0 || seconds >= 253402300800) return invalidApproval(path, 'invalid Unix seconds');
  return seconds;
}

/** Preserve the complete, server-sanitized snapshot; invalid JSON is not a usable fallback. */
export function normalizeApprovalInput(value: unknown, path = 'input'): string | null {
  if (value === null) return null;
  const raw = approvalString(value, path, true);
  try {
    const parsed: unknown = JSON.parse(raw);
    const visit = (item: unknown): void => {
      if (typeof item === 'number' && !Number.isFinite(item)) invalidApproval(path, 'non-finite JSON number');
      if (item && typeof item === 'object') Object.values(item).forEach(visit);
    };
    visit(parsed);
  } catch {
    return invalidApproval(path, 'invalid JSON snapshot');
  }
  return raw;
}

export function normalizeApprovalFilters(value: ApprovalSearchParams): ApprovalSearchParams {
  const input = approvalRecord(value, 'filters');
  approvalExactKeys(input, ['role', 'personalStatus', 'workflowId', 'inputKeyword', 'empId', 'createdFrom', 'createdTo', 'scope', 'limit', 'cursor'], 'filters');
  const result: ApprovalSearchParams = {};
  if (input.role !== undefined) result.role = approvalEnum(input.role, ['approver', 'notifier'], 'role');
  if (input.personalStatus !== undefined) result.personalStatus = approvalEnum(input.personalStatus, ['pending', 'handled', 'approved', 'rejected'], 'personalStatus');
  for (const key of ['workflowId', 'empId'] as const) {
    if (input[key] === undefined) continue;
    const text = approvalString(input[key], key).trim();
    if (text.length > 256) invalidApproval(key, 'maximum 256 characters');
    if (text) result[key] = text;
  }
  if (input.inputKeyword !== undefined) {
    const text = approvalString(input.inputKeyword, 'inputKeyword');
    if (text.length > 256) invalidApproval('inputKeyword', 'maximum 256 characters');
    result.inputKeyword = text;
  }
  if (input.scope !== undefined) result.scope = approvalEnum(input.scope, ['all'], 'scope');
  if (result.scope === 'all' && result.empId !== undefined) invalidApproval('empId', 'cannot combine with scope=all');
  for (const key of ['createdFrom', 'createdTo'] as const) {
    if (input[key] === undefined || input[key] === '') continue;
    result[key] = Math.ceil(normalizeApprovalDate(input[key], key));
  }
  if (typeof result.createdFrom === 'number' && typeof result.createdTo === 'number' && result.createdFrom >= result.createdTo) {
    invalidApproval('createdTo', 'must be later than createdFrom (exclusive upper bound)');
  }
  if (input.limit !== undefined) {
    if (typeof input.limit !== 'number' || !Number.isInteger(input.limit) || input.limit < 1 || input.limit > 100) invalidApproval('limit', 'expected integer in [1, 100]');
    result.limit = input.limit;
  }
  if (input.cursor !== undefined) {
    const cursor = approvalString(input.cursor, 'cursor', true);
    if (cursor.length > 256 || cursor !== cursor.trim()) invalidApproval('cursor', 'invalid cursor');
    result.cursor = cursor;
  }
  return result;
}

export function normalizeApprovalDisplay(value: unknown, path = 'display'): ApprovalDisplay {
  const record = approvalRecord(value, path);
  const keys = ['title', 'subtitle', 'confirmLabel', 'rejectLabel', 'notePlaceholder', 'pendingText', 'approvedText', 'rejectedText', 'footer'] as const;
  approvalExactKeys(record, keys, path);
  const result: ApprovalDisplay = {};
  for (const key of keys) {
    if (record[key] === undefined) continue;
    const text = approvalString(record[key], `${path}.${key}`);
    if (text.length > 1000) invalidApproval(`${path}.${key}`, 'maximum 1000 characters');
    result[key] = text;
  }
  return result;
}

export function getApprovalDisplay(type: string | null, custom?: ApprovalDisplay): Required<Omit<ApprovalDisplay, 'title'>> & { title?: string } {
  const supplement = type === 'SUPPLEMENT_COMPLETE', human = type === 'HUMAN_CONFIRM';
  return {
    subtitle: supplement ? '工单申请信息补充' : human ? '审批决策确认' : type === 'BUDGET_APPROVE' ? '预算审批' : type ?? '审批',
    confirmLabel: supplement ? '确认补充' : human ? '确认执行' : '同意', rejectLabel: '拒绝',
    notePlaceholder: supplement ? '补充说明（可选）' : '备注（可选）',
    pendingText: supplement ? '待补充' : human ? '待确认' : '待审批',
    approvedText: supplement ? '补充已提交' : human ? '决策已确认' : '审批已通过',
    rejectedText: '审批已拒绝', footer: '工作流审批',
    ...(custom === undefined ? {} : normalizeApprovalDisplay(custom)),
  };
}
