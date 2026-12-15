import { AceLoginRedirectError, BackendRequestError } from '@/services/backendApi/httpClient';
import {
  getWorkflowApproval,
  resolveWorkflowApproval,
  WorkflowApprovalContractError,
} from '@/services/backendApi/workflowWaitCards';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useLoginRedirectStore } from '@/stores/loginRedirectStore';
import { approvalResponse, resolutionResponse } from './fixtures';

// Exercise the actual httpClient; an active frontend identity must NOT leak into these URLs.
jest.mock('@/stores/identityStore', () => ({
  useIdentityStore: { getState: () => ({ currentIdentityId: 'browser-identity-not-authorization' }) },
}));

const originalFetch = global.fetch;
const BASE = '/openapi/v1/harnessflow/api/approval';

function response(data: unknown, status = 200, contentType = 'application/json'): Response {
  return new Response(typeof data === 'string' ? data : JSON.stringify(data), {
    status,
    headers: { 'Content-Type': contentType },
  });
}

beforeEach(() => {
  useErrorNotifyStore.getState().reset();
  useLoginRedirectStore.getState().reset();
});
afterEach(() => {
  global.fetch = originalFetch;
});

it('uses actual backendRequest Cookie credentials and a same-origin gateway GET without identity query', async () => {
  const fetcher = jest.fn().mockResolvedValue(response(approvalResponse()));
  global.fetch = fetcher;
  const signal = new AbortController().signal;
  await expect(getWorkflowApproval(12, signal)).resolves.toHaveProperty('id', 12);
  expect(fetcher).toHaveBeenCalledWith(`${BASE}/12`, {
    method: 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: undefined,
    credentials: 'include',
    signal,
  });
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});

it('serializes only an allowlisted decision and preserves pending through the real transport', async () => {
  const fetcher = jest.fn().mockResolvedValue(response(resolutionResponse()));
  global.fetch = fetcher;
  const input = { action: 'approve' as const, user_id: 'forged', empId: 'forged', authCode: 'forged' };
  await expect(resolveWorkflowApproval(12, input)).resolves.toHaveProperty('status', 'pending');
  expect(fetcher).toHaveBeenCalledWith(`${BASE}/12/resolve/session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'approve' }),
    credentials: 'include',
    signal: undefined,
  });
});

it.each([403, 404, 409, 500])(
  'surfaces HTTP %s inline without enqueueing a global notification or retrying the vote',
  async (status) => {
    const fetcher = jest.fn().mockResolvedValue(response({ error: 'failure', message: '审批失败' }, status));
    global.fetch = fetcher;
    await expect(resolveWorkflowApproval(12, { action: 'approve' })).rejects.toMatchObject({
      name: 'BackendRequestError',
      status,
    });
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(useErrorNotifyStore.getState().queue).toEqual([]);
  },
);

it('retains the existing login-gate behavior rather than treating HTTP 200 LOGIN as approval data', async () => {
  global.fetch = jest
    .fn()
    .mockResolvedValue(response({ actionType: 'LOGIN', buserviceErrorCode: 'USER_NOT_LOGIN', decisionBy: 'ACE' }));
  await expect(getWorkflowApproval(12)).rejects.toBeInstanceOf(AceLoginRedirectError);
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});

it('rejects an HTML login response even when the transport sees HTTP 200', async () => {
  global.fetch = jest.fn().mockResolvedValue(response('<html>login</html>', 200, 'text/html'));
  await expect(getWorkflowApproval(12)).rejects.toBeInstanceOf(WorkflowApprovalContractError);
});

it('does not turn a 409 conflict body with a terminal status into a successful decision', async () => {
  global.fetch = jest.fn().mockResolvedValue(
    response(
      {
        error: 'Conflict',
        message: '审批已处理',
        status: 'approved',
        approvedBy: ['0042'],
        rejectedBy: [],
      },
      409,
    ),
  );
  await expect(resolveWorkflowApproval(12, { action: 'approve' })).rejects.toBeInstanceOf(BackendRequestError);
  expect(useErrorNotifyStore.getState().queue).toEqual([]);
});
