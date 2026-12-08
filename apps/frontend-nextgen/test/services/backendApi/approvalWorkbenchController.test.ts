import { approvalWorkbenchController as controller } from '@/services/backendApi/approval/approvalWorkbenchController';
import { backendRequest } from '@/services/backendApi/httpClient';
import { ApprovalValidationError } from '@/domain/approvalWorkbench';
import type { ApprovalResolvePayload, ApprovalSearchParams } from '@/domain/approvalWorkbench';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const BASE = '/openapi/v1/harnessflow/api/approval';
const item = {
  cardId: 12, flowId: 'flow', nodeId: 'node', workflowId: 'wf', workflowTitle: null, message: '检查',
  approverIds: ['001', '002'], approverNames: ['', 'Two'], notificationIds: null, notificationNames: null,
  paramsJson: '{ "ticket": "literal_%" }', inputJson: null, inputSnapshotAt: 100,
  status: 'pending', taskStatus: 'pending', personalStatus: 'pending', canAct: false,
  actionability: 'unknown', createdAt: '2026-12-06T00:00:00.000Z', approvalUrl: '/approval/12',
};
const page = (extra: Record<string, unknown> = {}) => ({ role: 'approver', items: [item], nextCursor: null, page: { returned: 1, hasMore: false, nextCursor: null }, ...extra });
const detail = (extra: Record<string, unknown> = {}) => ({
  id: 12, flowId: 'flow', nodeId: 'node', workflowId: 'wf', workflowTitle: null, message: null,
  approverIds: ['001'], approverNames: ['One'], notificationIds: [], notificationNames: [],
  paramsJson: null, inputJson: '[1,2]', inputSnapshotAt: null,
  status: 'pending', taskStatus: 'pending', canAct: true, createdAt: 1796515200,
  approvalType: 'HUMAN_CONFIRM', cardFields: [{ label: 'x', value: 'y' }],
  approvalPolicy: 'all', approvedBy: [], rejectedBy: [], deliveryMode: 'card-web', resolvedAt: null,
  comment: null, runStatus: 'running', ...extra,
});
const resolved = { ok: true, action: 'approve', status: 'pending', approvedBy: ['001'], rejectedBy: [], comment: null };
beforeEach(() => request.mockReset());

describe('existing host auth/me observation (not an approval authorization grant)', () => {
  it.each([false, true])('reads existing host identity (admin=%s) without user_id injection', async isAdmin => {
    const signal = new AbortController().signal;
    request.mockResolvedValue({ userId: '00123', isAdmin, nickName: 'Reviewer', userName: 'account', avatarUrl: '', displayName: 'Reviewer', isSuperAdmin: true });
    await expect(controller.principal(signal)).resolves.toEqual({ userId: '00123', isAdmin });
    expect(request).toHaveBeenCalledWith('/openapi/v1/harnessflow/api/auth/me', { method: 'GET', injectUserId: false, signal });
  });
  it('ignores unrelated display roles instead of synthesizing approval administration', async () => {
    request.mockResolvedValue({ userId: '00123', isAdmin: false, role: 'admin', isSuperAdmin: true, isBenchAdmin: true });
    await expect(controller.principal()).resolves.toEqual({ userId: '00123', isAdmin: false });
    expect(request).toHaveBeenCalledTimes(1);
  });
  it.each([null, [], {}, { userId: '', isAdmin: false }, { userId: '  ', isAdmin: true }, { userId: 123, isAdmin: false },
    { userId: '1' }, { userId: '1', isAdmin: 'true' }, { userId: '1', isAdmin: 1 },
    { data: { userId: '1', isAdmin: true } },
  ])('rejects malformed host identity or missing/invalid isAdmin %p', async payload => {
    request.mockResolvedValue(payload);
    await expect(controller.principal()).rejects.toBeInstanceOf(ApprovalValidationError);
  });
});

describe('real cursor search contract', () => {
  it('uses normalized real GET parameters, signal and no identity injection', async () => {
    request.mockResolvedValue(page({ role: 'notifier', scope: 'all' }));
    const signal = new AbortController().signal;
    const params: ApprovalSearchParams = { role: 'notifier', personalStatus: 'handled', scope: 'all', workflowId: ' wf ', inputKeyword: ' literal_% ',
      createdFrom: '2026-12-06T00:00:00Z', createdTo: 1796601600, limit: 50, cursor: 'opaque_previous' };
    const result = await controller.search(params, signal);
    expect(request).toHaveBeenCalledWith(`${BASE}/search`, { method: 'GET', params: { ...params, workflowId: 'wf', createdFrom: 1796515200 }, injectUserId: false, signal });
    expect(result.items[0]).toMatchObject({ createdAt: 1796515200, inputSnapshotAt: 100, canAct: false, approverNames: ['', 'Two'] });
    expect(result.items[0].paramsJson).toBe(item.paramsJson);
    expect(result.page).toEqual({ returned: 1, hasMore: false, nextCursor: null });
  });
  it('preserves actual opaque cursor and short-page metadata without inventing total/offsets', async () => {
    const nextCursor = 'opaque_next_-1';
    request.mockResolvedValue(page({ nextCursor, page: { returned: 1, hasMore: true, nextCursor } }));
    const result = await controller.search({ role: 'approver', personalStatus: 'pending', empId: ' 001 ', limit: 20 });
    expect(result.nextCursor).toBe(nextCursor);
    expect(result).not.toHaveProperty('total');
    expect(request.mock.calls[0][1]?.params).toMatchObject({ empId: '001' });
    request.mockResolvedValue(page({ items: [], page: { returned: 0, hasMore: false, nextCursor: null } }));
    expect((await controller.search({ cursor: nextCursor })).items).toEqual([]);
  });
  it('keeps task/personal/admin matched statuses independent and server canAct authoritative', async () => {
    request.mockResolvedValue(page({ role: 'notifier', items: [{ ...item, canAct: true, personalStatus: 'approved' }] }));
    expect((await controller.search({ role: 'notifier' })).items[0]).toMatchObject({ canAct: true, personalStatus: 'approved' });
    request.mockResolvedValue(page({ scope: 'all', items: [{ ...item, personalStatus: null, matchedApprovers: [{ empId: '001', personalStatus: 'rejected' }] }] }));
    expect((await controller.search({ scope: 'all' })).items[0].matchedApprovers).toEqual([{ empId: '001', personalStatus: 'rejected' }]);
  });
  it.each([{}, { data: page() }, page({ role: 'notifier' }), page({ scope: 'all' }), page({ items: null }), page({ page: undefined }),
    page({ page: { returned: 2, hasMore: false, nextCursor: null } }),
    page({ nextCursor: 'next', page: { returned: 1, hasMore: false, nextCursor: 'next' } }),
    page({ nextCursor: 'next', page: { returned: 1, hasMore: true, nextCursor: null } }),
    page({ items: [], nextCursor: 'next', page: { returned: 0, hasMore: true, nextCursor: 'next' } }),
  ])('rejects malformed search/metadata without fallback %p', async value => {
    request.mockResolvedValue(value);
    await expect(controller.search({})).rejects.toBeInstanceOf(ApprovalValidationError);
  });
  it('requires notifier/all acknowledgement and rejects a cursor loop', async () => {
    request.mockResolvedValue(page());
    await expect(controller.search({ role: 'notifier' })).rejects.toThrow('role');
    await expect(controller.search({ scope: 'all' })).rejects.toThrow('scope');
    request.mockResolvedValue(page({ nextCursor: 'same', page: { returned: 1, hasMore: true, nextCursor: 'same' } }));
    await expect(controller.search({ cursor: 'same' })).rejects.toThrow('advance');
  });
  it.each(['cardId', 'flowId', 'nodeId', 'workflowId', 'workflowTitle', 'message', 'approverIds', 'approverNames', 'notificationIds', 'notificationNames',
    'paramsJson', 'inputJson', 'inputSnapshotAt', 'status', 'taskStatus', 'personalStatus', 'canAct', 'actionability', 'createdAt', 'approvalUrl'])('requires item field %s', async key => {
    const row: Record<string, unknown> = { ...item }; delete row[key];
    request.mockResolvedValue(page({ items: [row] }));
    await expect(controller.search({})).rejects.toBeInstanceOf(ApprovalValidationError);
  });
  it.each([{ canAct: 'true' }, { canAct: true, status: 'approved', taskStatus: 'approved' }, { status: 'handled' }, { taskStatus: 'rejected' },
    { personalStatus: 'handled' }, { paramsJson: 'invalid json' }, { inputSnapshotAt: 1796515200000 }, { approverIds: [1] },
  ])('rejects invalid item %p', async fields => {
    request.mockResolvedValue(page({ items: [{ ...item, ...fields }] }));
    await expect(controller.search({})).rejects.toBeInstanceOf(ApprovalValidationError);
  });
  it.each([{ limit: 0 }, { role: 'admin' }, { scope: 'all', empId: '1' }, { user_id: 'forged' }])('rejects invalid query before network %p', async params => {
    await expect(controller.search(params as ApprovalSearchParams)).rejects.toBeInstanceOf(ApprovalValidationError);
    expect(request).not.toHaveBeenCalled();
  });
});

describe('workbench detail', () => {
  it('reads workbench route and preserves exact section/display/history/snapshot fields', async () => {
    const sections = [{ id: 's', title: 'S', style: 'info', fields: [{ id: 'f', label: 'F', expectedLabel: '期望', actualLabel: '当前', expected: 'a', actual: 'b',
      actions: [{ key: 'accept', label: 'A', autoFill: 'auto', type: 'primary' }], customizable: false }] }];
    request.mockResolvedValue(detail({ createdAt: '2026-12-06T00:00:00Z', sections, display: { title: '确认' }, note: '已保存', detail: { s: { f: { action: 'accept', value: 'a' } } } }));
    const signal = new AbortController().signal;
    expect(await controller.detail(12, signal)).toMatchObject({ id: 12, createdAt: 1796515200, sections, display: { title: '确认' }, note: '已保存', inputJson: '[1,2]' });
    expect(request).toHaveBeenCalledWith(`${BASE}/workbench/12`, { method: 'GET', injectUserId: false, signal });
  });
  it.each([0, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1, '12/resolve', '12'])('rejects invalid detail/write id %p before backend', async id => {
    await expect(controller.detail(id as number)).rejects.toBeInstanceOf(ApprovalValidationError);
    await expect(controller.resolve(id as number, { action: 'approve' })).rejects.toBeInstanceOf(ApprovalValidationError);
    expect(request).not.toHaveBeenCalled();
  });
  it.each([detail({ id: 13 }), detail({ sections: null }), detail({ sections: 'unknown' }),
    detail({ sections: [{ id: 's', title: 'S', fields: [{ id: 'f', label: 'F', actions: false }] }] }),
    detail({ approvedBy: '1' }), detail({ cardFields: {} }), detail({ canAct: undefined }), detail({ display: { title: 1 } }), detail({ runStatus: false }),
  ])('throws invalid detail/sections without empty-content fallback %p', async value => {
    request.mockResolvedValue(value);
    await expect(controller.detail(12)).rejects.toBeInstanceOf(ApprovalValidationError);
  });
});

describe('single non-retried session write', () => {
  it('posts only action/comment/detail with abort and retains real still-pending policy outcome', async () => {
    request.mockResolvedValue(resolved);
    const signal = new AbortController().signal;
    const payload = { action: 'approve' as const, comment: '提交', detail: { s: { f: { action: 'accept', value: false } } } };
    expect(await controller.resolve(12, payload, signal)).toEqual(resolved);
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith(`${BASE}/12/resolve/session`, { method: 'POST', data: payload, retryOnTransient: false, injectUserId: false, signal });
  });
  it('supports legacy absent action using only the known submitted vote, not guessed task completion', async () => {
    request.mockResolvedValue({ ok: true, status: 'pending', approvedBy: [], rejectedBy: ['001'] });
    expect(await controller.resolve(12, { action: 'reject' })).toMatchObject({ action: 'reject', status: 'pending' });
  });
  it.each([{}, { ...resolved, ok: false }, { ...resolved, status: 'handled' }, { ...resolved, action: 'reject' },
    { ...resolved, error: 'not committed' }, { ...resolved, approvedBy: null },
  ])('never fabricates success from invalid write response %p', async value => {
    request.mockResolvedValue(value);
    await expect(controller.resolve(12, { action: 'approve' })).rejects.toBeInstanceOf(ApprovalValidationError);
    expect(request).toHaveBeenCalledTimes(1);
  });
  it.each([{ action: 'approve', comment: '中'.repeat(3334) }, { action: 'approve', detail: { x: 'x'.repeat(64000) } }, { action: 'approve', detail: [] }])('checks write bytes/type before sending %p', async payload => {
    await expect(controller.resolve(12, payload as ApprovalResolvePayload)).rejects.toBeInstanceOf(ApprovalValidationError);
    expect(request).not.toHaveBeenCalled();
  });
});

it.each([401, 403, 409, 422, 503])('propagates exact status %s error for all calls, no fallback/retry', async status => {
  const error = Object.assign(new Error(`HTTP ${status}`), { status, data: { code: 'actual', message: 'server error' } });
  request.mockRejectedValue(error);
  for (const operation of [() => controller.principal(), () => controller.search({}), () => controller.detail(12), () => controller.resolve(12, { action: 'approve' })]) {
    await expect(operation()).rejects.toBe(error);
  }
  expect(request).toHaveBeenCalledTimes(4);
});

it('propagates abort/network/auth sentinels unmodified and never retries uncertain writes', async () => {
  for (const error of [Object.assign(new Error('aborted'), { name: 'AbortError' }), new TypeError('network failure'), Object.assign(new Error('login'), { name: 'AceLoginRedirectError' })]) {
    request.mockRejectedValue(error);
    await expect(controller.resolve(12, { action: 'approve' })).rejects.toBe(error);
  }
  expect(request).toHaveBeenCalledTimes(3);
});
