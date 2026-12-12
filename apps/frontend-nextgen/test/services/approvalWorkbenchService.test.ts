import type {
  ApprovalDetail,
  ApprovalPage,
  ApprovalPrincipal,
  ApprovalResolvePayload,
  ApprovalResolveResult,
  ApprovalSearchParams,
} from '@/domain/approvalWorkbench';
import { approvalWorkbenchService as service } from '@/services/approvalWorkbenchService';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';

jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({
  approvalWorkbenchController: {
    principal: jest.fn(),
    search: jest.fn(),
    detail: jest.fn(),
    resolve: jest.fn(),
  },
}));

const controller = jest.mocked(approvalWorkbenchController);
const principal: ApprovalPrincipal = { userId: '000123', isAdmin: false };
const page: ApprovalPage = {
  role: 'notifier',
  scope: 'all',
  items: [],
  nextCursor: 'opaque_next',
  page: { returned: 0, hasMore: true, nextCursor: 'opaque_next' },
};
const detail: ApprovalDetail = {
  id: 12,
  flowId: 'flow-12',
  nodeId: 'approval',
  workflowId: 'workflow-1',
  workflowTitle: 'Expense review',
  approvalType: 'HUMAN_CONFIRM',
  message: 'Please review',
  cardFields: [],
  approvalPolicy: 'all',
  approvedBy: [],
  rejectedBy: [],
  status: 'pending',
  taskStatus: 'pending',
  deliveryMode: 'inbox',
  createdAt: 1796515200,
  resolvedAt: null,
  comment: null,
  runStatus: null,
  approverIds: ['000123'],
  approverNames: ['Reviewer'],
  notificationIds: [],
  notificationNames: [],
  paramsJson: null,
  inputJson: null,
  inputSnapshotAt: null,
  isApprover: true,
  canAct: true,
};
const resolved: ApprovalResolveResult = {
  ok: true,
  action: 'approve',
  status: 'approved',
  approvedBy: ['000123'],
  rejectedBy: [],
};

function searchParams(): ApprovalSearchParams {
  return {
    role: 'notifier',
    personalStatus: 'handled',
    scope: 'all',
    workflowId: ' workflow-1 ',
    inputKeyword: ' literal_% ',
    empId: ' 000123 ',
    createdFrom: '2026-12-06T00:00:00Z',
    createdTo: 1796601600,
    limit: 50,
    cursor: 'opaque_previous',
  };
}

function resolvePayload(): ApprovalResolvePayload {
  return {
    action: 'approve',
    comment: '  Keep this draft exactly  ',
    detail: { checks: { decision: 'customize', value: ' untouched ', expected: null } },
  };
}

function expectSingleDelegations(params: ApprovalSearchParams, payload: ApprovalResolvePayload, signal?: AbortSignal) {
  expect(controller.principal.mock.calls).toEqual([[signal]]);
  expect(controller.search.mock.calls).toEqual([[params, signal]]);
  expect(controller.detail.mock.calls).toEqual([[12, signal]]);
  expect(controller.resolve.mock.calls).toEqual([[12, payload, signal]]);
  expect(controller.search.mock.calls[0][0]).toBe(params);
  expect(controller.resolve.mock.calls[0][1]).toBe(payload);
  expect(controller.principal.mock.calls[0][0]).toBe(signal);
  expect(controller.search.mock.calls[0][1]).toBe(signal);
  expect(controller.detail.mock.calls[0][1]).toBe(signal);
  expect(controller.resolve.mock.calls[0][2]).toBe(signal);
}

beforeEach(() => jest.resetAllMocks());

describe('approval workbench service direct delegation', () => {
  it.each([true, false])('preserves arguments, promises and results (signal=%s)', async (withSignal) => {
    const signal = withSignal ? new AbortController().signal : undefined;
    const params = searchParams();
    const payload = resolvePayload();
    const principalPromise = Promise.resolve(principal);
    const searchPromise = Promise.resolve(page);
    const detailPromise = Promise.resolve(detail);
    const resolvePromise = Promise.resolve(resolved);
    controller.principal.mockReturnValue(principalPromise);
    controller.search.mockReturnValue(searchPromise);
    controller.detail.mockReturnValue(detailPromise);
    controller.resolve.mockReturnValue(resolvePromise);

    const results = withSignal
      ? [
          service.principal(signal),
          service.search(params, signal),
          service.detail(12, signal),
          service.resolve(12, payload, signal),
        ]
      : [service.principal(), service.search(params), service.detail(12), service.resolve(12, payload)];

    expect(results[0]).toBe(principalPromise);
    expect(results[1]).toBe(searchPromise);
    expect(results[2]).toBe(detailPromise);
    expect(results[3]).toBe(resolvePromise);
    await expect(results[0]).resolves.toBe(principal);
    await expect(results[1]).resolves.toBe(page);
    await expect(results[2]).resolves.toBe(detail);
    await expect(results[3]).resolves.toBe(resolved);
    expectSingleDelegations(params, payload, signal);
    expect(params).toEqual(searchParams());
    expect(payload).toEqual(resolvePayload());
    expect(params).not.toHaveProperty('user_id');
    expect(payload).not.toHaveProperty('user_id');
  });

  it.each(['unknown', 401, 403, 409, 422, 503])('preserves %s errors without retry or fallback', async (status) => {
    const error =
      status === 'unknown' ? new Error('Unknown failure') : Object.assign(new Error('Request failed'), { status });
    const signal = new AbortController().signal;
    const params = searchParams();
    const payload = resolvePayload();
    const principalPromise = Promise.reject<ApprovalPrincipal>(error);
    const searchPromise = Promise.reject<ApprovalPage>(error);
    const detailPromise = Promise.reject<ApprovalDetail>(error);
    const resolvePromise = Promise.reject<ApprovalResolveResult>(error);
    controller.principal.mockReturnValue(principalPromise);
    controller.search.mockReturnValue(searchPromise);
    controller.detail.mockReturnValue(detailPromise);
    controller.resolve.mockReturnValue(resolvePromise);

    const results = [
      service.principal(signal),
      service.search(params, signal),
      service.detail(12, signal),
      service.resolve(12, payload, signal),
    ];
    expect(results[0]).toBe(principalPromise);
    expect(results[1]).toBe(searchPromise);
    expect(results[2]).toBe(detailPromise);
    expect(results[3]).toBe(resolvePromise);
    await Promise.all(results.map((result) => expect(result).rejects.toBe(error)));
    expectSingleDelegations(params, payload, signal);
    expect(params).toEqual(searchParams());
    expect(payload).toEqual(resolvePayload());
    expect(params).not.toHaveProperty('user_id');
    expect(payload).not.toHaveProperty('user_id');
  });
});
