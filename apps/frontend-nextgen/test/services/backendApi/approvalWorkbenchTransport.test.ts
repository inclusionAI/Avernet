import { approvalWorkbenchController as controller } from '@/services/backendApi/approval/approvalWorkbenchController';
import { setApiUrlResolver } from '@/services/backendApi/apiBaseUrl';
import { BackendRequestError } from '@/services/backendApi/httpClient';

jest.mock('@/stores/identityStore', () => ({
  useIdentityStore: { getState: () => ({ currentIdentityId: 'human_999999' }) },
}));

const originalFetch = global.fetch;
const fetcher = jest.fn();
const BASE = '/openapi/v1/harnessflow/api';
const profile = { userId: '000123', isAdmin: false, nickName: 'Reviewer', isSuperAdmin: true };
const response = (body: unknown, status = 200) => ({
  ok: status >= 200 && status < 300, status,
  headers: { get: () => 'application/json' }, json: async () => body,
});

beforeEach(() => {
  fetcher.mockReset();
  global.fetch = fetcher;
  setApiUrlResolver(null);
});
afterEach(() => {
  global.fetch = originalFetch;
  setApiUrlResolver(null);
});

it('uses the real shared request chain for existing auth/me and cursor search, not the new identity route', async () => {
  fetcher.mockResolvedValueOnce(response(profile)).mockResolvedValueOnce(response({
    role: 'approver', items: [], nextCursor: null, page: { returned: 0, hasMore: false, nextCursor: null },
  }));
  await expect(controller.principal()).resolves.toEqual({ userId: '000123', isAdmin: false });
  await expect(controller.search({ role: 'approver', personalStatus: 'pending', limit: 20 })).resolves.toMatchObject({ items: [] });
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    `${BASE}/auth/me`, `${BASE}/approval/search?role=approver&personalStatus=pending&limit=20`,
  ]);
  for (const [, options] of fetcher.mock.calls) {
    expect(options).toMatchObject({ method: 'GET', credentials: 'include' });
    expect(options.body).toBeUndefined();
    expect(options.headers).toEqual({ 'Content-Type': 'application/json' });
  }
});

it.each([401, 403, 503])('does not convert auth/me success into approval access (HTTP %s)', async (status) => {
  fetcher.mockResolvedValueOnce(response({ ...profile, isAdmin: true }))
    .mockResolvedValue(response({ message: 'Approval session/origin rejected' }, status));
  await expect(controller.principal()).resolves.toEqual({ userId: '000123', isAdmin: true });
  for (const operation of [() => controller.search({}), () => controller.detail(12)]) {
    // Preserve shared OAuth 401 login handling; never suppress its fail-closed sentinel.
    await expect(operation()).rejects.toMatchObject(
      status === 401 ? { name: 'AceLoginRedirectError' } : { name: 'BackendRequestError', status },
    );
  }
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    `${BASE}/auth/me`, `${BASE}/approval/search`, `${BASE}/approval/workbench/12`,
  ]);
});

it('preserves the existing URL seam and browser-owned origin/metadata when cross-origin session writes are denied', async () => {
  setApiUrlResolver((url) => `https://gateway.example.test${url}`);
  fetcher.mockResolvedValue(response({ message: '审批请求来源不可信' }, 403));
  const payload = { action: 'approve' as const, comment: 'Reviewed' };
  await expect(controller.resolve(12, payload)).rejects.toBeInstanceOf(BackendRequestError);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(fetcher).toHaveBeenCalledWith(`https://gateway.example.test${BASE}/approval/12/resolve/session`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload), signal: undefined,
  });
});

it('never retries or fabricates success after an uncertain session write', async () => {
  const failure = new TypeError('Connection closed before the result was received');
  fetcher.mockRejectedValue(failure);
  await expect(controller.resolve(12, { action: 'reject' })).rejects.toBe(failure);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
