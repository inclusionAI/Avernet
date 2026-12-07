import {
  APPROVAL_COMMENT_MAX_BYTES, APPROVAL_DETAIL_MAX_BYTES, ApprovalValidationError,
  buildApprovalDetailPayload, getApprovalDisplay, normalizeApprovalDate, normalizeApprovalDisplay,
  normalizeApprovalFilters, normalizeApprovalInput, normalizeApprovalResolvePayload, normalizeApprovalStatus,
  parseApprovalSections, validateApprovalSections,
} from '@/domain/approvalWorkbench';
import type { ApprovalPageSize, ApprovalResolvePayload, ApprovalSearchParams, ApprovalSection, ApprovalSelection } from '@/domain/approvalWorkbench';

const sections: ApprovalSection[] = [{
  id: 'check', title: '核对', style: 'warning', icon: '!', description: '确认差异', fields: [
    { id: 'version', label: '版本', expected: 'v2', expectedLabel: '预期', actual: 'v1', actualLabel: '当前',
      actions: [{ key: 'accept', label: '采纳', type: 'primary' }, { key: 'keep', label: '保留', type: 'default' },
        { key: 'manual', label: '指定', type: 'danger', autoFill: 'v3' }, { key: 'customize', label: '自定义' }],
      customizable: true, placeholder: '请输入' },
    { id: 'readonly', label: '备注', expected: '只读' },
  ],
}];
const select = (action: string, value?: string): ApprovalSelection => ({ check: { version: { action, ...(value === undefined ? {} : { value }) } } });

describe('approval normalization', () => {
  it('exports all UI page presets including 10', () => {
    const presets: ApprovalPageSize[] = [10, 20, 50, 100];
    for (const limit of presets) expect(normalizeApprovalFilters({ limit }).limit).toBe(limit);
  });
  it.each(['pending', 'approved', 'rejected'])('preserves strict status %s', status => expect(normalizeApprovalStatus(status)).toBe(status));
  it.each(['handled', 'APPROVED', '', null, undefined, 1])('rejects unknown task status %p', status => {
    expect(() => normalizeApprovalStatus(status)).toThrow(ApprovalValidationError);
  });
  it('accepts seconds and timezone ISO consistently without guessing milliseconds', () => {
    const seconds = 1796515200;
    expect(normalizeApprovalDate(seconds)).toBe(seconds);
    expect(normalizeApprovalDate('2026-12-06T00:00:00Z')).toBe(seconds);
    expect(normalizeApprovalDate('2026-12-06T08:00:00+08:00')).toBe(seconds);
    expect(normalizeApprovalDate('2026-12-06T00:00:00.125Z')).toBe(seconds + 0.125);
    expect(normalizeApprovalDate(0)).toBe(0);
  });
  it.each([NaN, Infinity, -1, 1796515200000, null, '', '2026-12-06', '2026-12-06T00:00:00', '2026-02-30T00:00:00Z', '2026-13-01T00:00:00Z'])('rejects invalid/ambiguous date %p', date => {
    expect(() => normalizeApprovalDate(date)).toThrow(ApprovalValidationError);
  });
  it('normalizes identifiers/dates but preserves literal input keyword and opaque cursor', () => {
    const source: ApprovalSearchParams = { role: 'notifier', personalStatus: 'handled', workflowId: ' wf ', empId: ' 00123 ', inputKeyword: ' a_% ',
      createdFrom: '2026-12-06T00:00:00.001Z', createdTo: '2026-12-07T00:00:00Z', limit: 1, cursor: 'opaque_-1' };
    expect(normalizeApprovalFilters(source)).toEqual({ ...source, workflowId: 'wf', empId: '00123', createdFrom: 1796515201, createdTo: 1796601600 });
    expect(source.workflowId).toBe(' wf ');
    expect(normalizeApprovalFilters({ workflowId: ' ', empId: '', createdFrom: '', inputKeyword: '' })).toEqual({ inputKeyword: '' });
    expect(normalizeApprovalFilters({})).toEqual({});
  });
  it.each([
    { role: 'admin' }, { scope: 'mine' }, { personalStatus: 'all' }, { inputKeyword: 1 }, { inputKeyword: 'x'.repeat(257) },
    { workflowId: null }, { limit: 0 }, { limit: 101 }, { limit: 1.5 }, { cursor: '' }, { cursor: ' opaque ' },
    { createdFrom: 2, createdTo: 2 }, { scope: 'all', empId: '1' }, { user_id: 'spoof' },
  ])('rejects invalid search boundary %p', params => {
    expect(() => normalizeApprovalFilters(params as ApprovalSearchParams)).toThrow(ApprovalValidationError);
  });
  it('keeps JSON scalar/array/object snapshots complete and keeps null unavailable', () => {
    for (const raw of ['null', 'true', '1', '"str"', '[1,2]', '{ "x": [1,2] }']) expect(normalizeApprovalInput(raw)).toBe(raw);
    expect(normalizeApprovalInput(null)).toBeNull();
    for (const bad of [undefined, {}, '', '{oops}', '1e999']) expect(() => normalizeApprovalInput(bad)).toThrow(ApprovalValidationError);
  });
  it('uses exact legacy display semantics and validates overrides', () => {
    expect(getApprovalDisplay('SUPPLEMENT_COMPLETE')).toMatchObject({ confirmLabel: '确认补充', pendingText: '待补充' });
    expect(getApprovalDisplay('HUMAN_CONFIRM')).toMatchObject({ confirmLabel: '确认执行', approvedText: '决策已确认' });
    expect(getApprovalDisplay('BUDGET_APPROVE', { title: '预算', confirmLabel: '批准' })).toMatchObject({ title: '预算', subtitle: '预算审批', confirmLabel: '批准' });
    expect(getApprovalDisplay(null).subtitle).toBe('审批');
    expect(() => normalizeApprovalDisplay({ title: 'x'.repeat(1001) })).toThrow();
    expect(() => normalizeApprovalDisplay({ footer: 1 })).toThrow();
    expect(() => normalizeApprovalDisplay({ arbitrary: 'bad' })).toThrow();
  });
});

describe('exact section contract and selection helpers', () => {
  it('parses the full panel shape without dropping labels, action styles or autoFill', () => {
    expect(parseApprovalSections(sections)).toEqual(sections);
    expect(validateApprovalSections(sections, select('accept'))).toBeNull();
    expect(validateApprovalSections([], {})).toBeNull();
  });
  const malformed = [null, {}, 'unknown', [{ id: 's', title: 's', fields: {} }],
    [{ id: 's', title: 's', fields: [], style: 'blue' }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f', actual: 1 }] }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f', customizable: 'true' }] }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f', actions: [{ key: 'ok', label: 'OK', type: 'warning' }] }] }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f', required: true }] }],
    [{ id: 's', title: 's', fields: [] }, { id: 's', title: 's', fields: [] }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f' }, { id: 'f', label: 'f' }] }],
    [{ id: 's', title: 's', fields: [{ id: 'f', label: 'f', actions: [{ key: 'ok', label: 'ok' }, { key: 'ok', label: 'ok' }] }] }],
  ];
  it.each(malformed.map(value => [value]))('throws for malformed or ambiguous sections %p', value => expect(() => parseApprovalSections(value)).toThrow(ApprovalValidationError));
  it.each([{}, { check: {} }, { check: { version: { action: 'unknown' } } },
    { check: { version: { action: 'customize', value: '  ' } } }, { extra: {} },
    { check: { version: { action: 'accept' }, readonly: { action: 'accept' } } },
    { check: { version: { action: 'accept', value: 1 } } },
  ])('rejects incomplete, stale, forged or empty custom selections %p', selection => {
    expect(validateApprovalSections(sections, selection as ApprovalSelection)).not.toBeNull();
    expect(() => buildApprovalDetailPayload(sections, selection as ApprovalSelection)).toThrow(ApprovalValidationError);
  });
  it('requires a value for customizable-only fields too', () => {
    const custom: ApprovalSection[] = [{ id: 's', title: 'S', fields: [{ id: 'f', label: 'F', customizable: true }] }];
    expect(validateApprovalSections(custom, {})).not.toBeNull();
    expect(validateApprovalSections(custom, { s: { f: { action: 'customize', value: 'yes' } } })).toBeNull();
  });
  it.each([['accept', undefined, 'v2', '采纳'], ['keep', undefined, 'v1', '保留'], ['manual', undefined, 'v3', '指定'],
    ['manual', '', '', '指定'], ['customize', ' 手写 ', ' 手写 ', '自定义']] as const)('derives %s detail using panel precedence', (action, value, derived, label) => {
    expect(buildApprovalDetailPayload(sections, select(action, value))).toEqual({ check: { version: { action, actionLabel: label, value: derived, expected: 'v2', actual: 'v1' } } });
  });
  it('emits absent derived values as null without mutating selection/prototypes', () => {
    const special: ApprovalSection[] = [{ id: '__proto__', title: 'S', fields: [{ id: 'constructor', label: 'F', actions: [{ key: 'ok', label: 'OK' }] }] }];
    const selection = JSON.parse('{"__proto__":{"constructor":{"action":"ok"}}}');
    const before = JSON.stringify(selection);
    const payload = buildApprovalDetailPayload(special, selection);
    expect(JSON.stringify(payload)).toBe('{"__proto__":{"constructor":{"action":"ok","actionLabel":"OK","value":null,"expected":null,"actual":null}}}');
    expect(Object.getPrototypeOf(payload)).toBe(Object.prototype);
    expect(JSON.stringify(selection)).toBe(before);
  });
});

describe('resolve serialized UTF-8 byte budgets', () => {
  it('accepts exact limits and rejects one byte over, including multibyte text', () => {
    expect(APPROVAL_COMMENT_MAX_BYTES).toBe(10000);
    expect(APPROVAL_DETAIL_MAX_BYTES).toBe(64000);
    expect(normalizeApprovalResolvePayload({ action: 'approve', comment: '😀'.repeat(2500) }).comment).toHaveLength(5000);
    expect(() => normalizeApprovalResolvePayload({ action: 'approve', comment: '😀'.repeat(2500) + 'x' })).toThrow();
    const detail = { x: 'x'.repeat(64000 - JSON.stringify({ x: '' }).length) };
    expect(normalizeApprovalResolvePayload({ action: 'reject', detail }).detail).toEqual(detail);
    expect(() => normalizeApprovalResolvePayload({ action: 'approve', detail: { x: detail.x + 'x' } })).toThrow();
    expect(() => normalizeApprovalResolvePayload({ action: 'approve', detail: { x: '中'.repeat(22000) } })).toThrow();
  });
  it('preserves blank comments and false/zero/null nested values', () => {
    const payload: ApprovalResolvePayload = { action: 'approve', comment: ' ', detail: { x: [null, 0, false, { x: 'ok' }] } };
    expect(normalizeApprovalResolvePayload(payload)).toEqual(payload);
    expect(normalizeApprovalResolvePayload(payload)).not.toBe(payload);
  });
  it.each([{ action: 'all' }, { action: 'approve', comment: null }, { action: 'approve', detail: null },
    { action: 'approve', detail: [] }, { action: 'approve', detail: { x: undefined } },
    { action: 'approve', detail: { x: NaN } }, { action: 'approve', detail: { x: new Date() } }, { action: 'approve', authCode: 'forged' },
  ])('rejects invalid/lossy payload %p', value => expect(() => normalizeApprovalResolvePayload(value as ApprovalResolvePayload)).toThrow(ApprovalValidationError));
  it('rejects cycles, sparse arrays, bigint and functions', () => {
    const cyclic: Record<string, unknown> = {}; cyclic.self = cyclic;
    for (const detail of [cyclic, { x: Array(1) }, { x: BigInt(1) }, { x: () => 1 }]) {
      expect(() => normalizeApprovalResolvePayload({ action: 'approve', detail } as ApprovalResolvePayload)).toThrow(ApprovalValidationError);
    }
  });
});
