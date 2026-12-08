import { backendRequest } from '@/services/backendApi/httpClient';
import { listSpaceAccessibleWorkflows } from '@/services/backendApi/workflows/spaceWorkflowController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
beforeEach(() => request.mockReset());

it('uses the same-origin ClawWeb endpoint and disables implicit user_id injection', async () => {
  const response = { items: [], total: 0, page: 1, pageSize: 100, revision: 'a'.repeat(64) };
  request.mockResolvedValue(response);
  const signal = new AbortController().signal;
  await expect(listSpaceAccessibleWorkflows({ spaceId: '9007199254740993' }, signal)).resolves.toBe(response);
  expect(request).toHaveBeenCalledWith('/api/workflows/space-accessible', {
    method: 'GET',
    params: { spaceId: '9007199254740993', page: 1, pageSize: 100 },
    injectUserId: false,
    signal,
  });
});

it('passes only declared filters and paging, never caller-supplied identity/candidate fields', async () => {
  await listSpaceAccessibleWorkflows({
    spaceId: '97',
    page: 2,
    pageSize: 20,
    search: 'invoice_%',
    revision: 'b'.repeat(64),
    userId: 'forged',
    botIds: ['forged'],
  } as any);
  expect(request).toHaveBeenCalledWith('/api/workflows/space-accessible', {
    method: 'GET',
    params: { spaceId: '97', page: 2, pageSize: 20, search: 'invoice_%', revision: 'b'.repeat(64) },
    injectUserId: false,
    signal: undefined,
  });
});
