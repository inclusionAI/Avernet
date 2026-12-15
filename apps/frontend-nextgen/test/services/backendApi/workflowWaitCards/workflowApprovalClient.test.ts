import { backendRequest } from '@/services/backendApi/httpClient';
import { getWorkflowApproval, resolveWorkflowApproval } from '@/services/backendApi/workflowWaitCards';
import { approvalResponse, resolutionResponse } from './fixtures';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const BASE = '/openapi/v1/harnessflow/api/approval';

beforeEach(() => request.mockReset());

it('gets formal details through the gateway without browser-supplied identity', async () => {
  request.mockResolvedValue(approvalResponse());
  const signal = new AbortController().signal;
  const result = await getWorkflowApproval('12', signal);
  expect(request).toHaveBeenCalledWith(`${BASE}/12`, {
    method: 'GET',
    injectUserId: false,
    suppressErrorNotification: true,
    signal,
  });
  expect(result).toMatchObject({ id: 12, flowId: 'flow-1', nodeId: 'review', status: 'pending' });
  expect(result.isApprover).toBe(false); // Hint only, never used to block fetching/resolving.
});

it.each([1, Number.MAX_SAFE_INTEGER, '1', String(Number.MAX_SAFE_INTEGER)])(
  'accepts unambiguous positive safe integer id %p',
  async (id) => {
    request.mockResolvedValue(approvalResponse({ id: Number(id) }));
    await expect(getWorkflowApproval(id)).resolves.toMatchObject({ id: Number(id) });
    expect(request.mock.calls[0][0]).toBe(`${BASE}/${id}`);
  },
);

it.each([
  0,
  -1,
  1.5,
  NaN,
  Infinity,
  Number.MAX_SAFE_INTEGER + 1,
  '',
  '0',
  '01',
  '-1',
  '1.5',
  '1e2',
  '+12',
  ' 12',
  '12 ',
  '12suffix',
  '12/resolve',
  '12?empId=0042',
  '9007199254740993',
  null,
  undefined,
  true,
  {},
  [],
])('rejects ambiguous/unsafe id %p before either request', async (id) => {
  await expect(getWorkflowApproval(id as number)).rejects.toThrow();
  await expect(resolveWorkflowApproval(id as number, { action: 'approve' })).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

it('rejects a different response id rather than binding another approval', async () => {
  request.mockResolvedValue(approvalResponse({ id: 13 }));
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});

it('posts only the declared decision to the server-verified Cookie session route', async () => {
  const detail = { assetSelection: { authAsset: { action: 'customize', value: 'project.table' } } };
  const input = {
    action: 'approve' as const,
    comment: '已核对',
    detail,
    empId: 'forged',
    user_id: 'forged',
    userId: 'forged',
    authCode: 'untrusted',
  };
  request.mockResolvedValue(resolutionResponse({ comment: '已核对' }));
  await expect(resolveWorkflowApproval('12', input)).resolves.toEqual(resolutionResponse({ comment: '已核对' }));
  expect(request).toHaveBeenCalledWith(`${BASE}/12/resolve/session`, {
    method: 'POST',
    data: { action: 'approve', comment: '已核对', detail },
    injectUserId: false,
    suppressErrorNotification: true,
  });
});

it('keeps pending countersign results even when ok and action are approve', async () => {
  request.mockResolvedValue(resolutionResponse());
  await expect(resolveWorkflowApproval(12, { action: 'approve' })).resolves.toMatchObject({
    ok: true,
    status: 'pending',
    approvedBy: ['0042'],
    rejectedBy: [],
  });
});

it.each(['pending', 'approved', 'rejected'] as const)('preserves authoritative decision status %s', async (status) => {
  request.mockResolvedValue(resolutionResponse({ status }));
  await expect(resolveWorkflowApproval(12, { action: 'approve' })).resolves.toHaveProperty('status', status);
});

it('supports rejecting without inventing a required comment', async () => {
  request.mockResolvedValue(
    resolutionResponse({ action: 'reject', status: 'rejected', approvedBy: [], rejectedBy: ['0042'] }),
  );
  await expect(resolveWorkflowApproval(12, { action: 'reject' })).resolves.toHaveProperty('status', 'rejected');
  expect(request.mock.calls[0][1]?.data).toEqual({ action: 'reject' });
});

it.each([
  null,
  {},
  { action: 'approved' },
  { action: 'approve', comment: null },
  { action: 'approve', comment: 1 },
  { action: 'approve', detail: [] },
  { action: 'approve', detail: null },
  { action: 'approve', detail: 'text' },
  { action: 'approve', detail: new Date(0) },
  { action: 'approve', detail: { value: Infinity } },
  { action: 'approve', detail: { value: BigInt(1) } },
  { action: 'approve', detail: { value: undefined } },
  { action: 'approve', detail: { value: new Array(1) } },
  { action: 'approve', detail: { value: () => 'ignored' } },
])('rejects invalid mutation input %p without sending', async (input) => {
  await expect(resolveWorkflowApproval(12, input as never)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

it('rejects cyclic detail instead of issuing a partial decision', async () => {
  const detail: Record<string, unknown> = {};
  detail.self = detail;
  await expect(resolveWorkflowApproval(12, { action: 'approve', detail })).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

it.each([401, 403, 404, 409, 500])('propagates HTTP %s without manufacturing a successful decision', async (status) => {
  const error = Object.assign(new Error('server failure'), { status });
  request.mockRejectedValue(error);
  await expect(getWorkflowApproval(12)).rejects.toBe(error);
  await expect(resolveWorkflowApproval(12, { action: 'approve' })).rejects.toBe(error);
});

it('propagates cancellation and login redirect errors unchanged', async () => {
  for (const name of ['AbortError', 'AceLoginRedirectError']) {
    const error = Object.assign(new Error(name), { name });
    request.mockRejectedValueOnce(error);
    await expect(getWorkflowApproval(12, new AbortController().signal)).rejects.toBe(error);
  }
});

it.each([
  { ok: true },
  null,
  [],
  '<html>login</html>',
  { success: true, data: resolutionResponse() },
  resolutionResponse({ ok: false }),
  resolutionResponse({ ok: 'true' }),
  resolutionResponse({ status: undefined }),
  resolutionResponse({ status: 'waiting' }),
  resolutionResponse({ status: 'expired' }),
  resolutionResponse({ status: 'cancelled' }),
  resolutionResponse({ action: 'reject' }),
  resolutionResponse({ approvedBy: '0042' }),
  resolutionResponse({ rejectedBy: [1] }),
  resolutionResponse({ comment: {} }),
])('rejects unknown/malformed resolution %p', async (response) => {
  request.mockResolvedValue(response);
  await expect(resolveWorkflowApproval(12, { action: 'approve' })).rejects.toThrow();
});
