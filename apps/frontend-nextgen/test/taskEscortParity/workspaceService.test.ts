import { backendRequest } from '@/services/backendApi/httpClient';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const item = (workflowId: string) => ({ workflowId, title: workflowId, packId: null, updatedAt: 0, ownerId: null });
const REVISION = 'a'.repeat(64);
const envelope = (items: unknown[], total = items.length, page = 1) => ({
  items,
  total,
  page,
  pageSize: 100,
  revision: REVISION,
});
beforeEach(() => request.mockReset());

it('loads every scoped page with the same signal, no client identity and no invented statistics', async () => {
  const signal = new AbortController().signal;
  request.mockResolvedValueOnce(
    envelope(
      Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
      101,
    ),
  );
  request.mockResolvedValueOnce(envelope([{ ...item('last-page'), title: 'Last', ownerId: 'owner-a' }], 101, 2));
  const rows = await readTaskEscortWorkflows('97', signal);
  expect(rows).toHaveLength(101);
  expect(rows.at(-1)).toEqual({ id: 'last-page', title: 'Last', runCount: null, lastStatus: null, ownerId: 'owner-a' });
  expect(request.mock.calls).toEqual(
    [1, 2].map((page) => [
      '/api/workflows/space-accessible',
      {
        method: 'GET',
        params: { spaceId: '97', page, pageSize: 100, ...(page > 1 ? { revision: REVISION } : {}) },
        injectUserId: false,
        signal,
      },
    ]),
  );
});

it.each([
  {},
  { items: null },
  envelope([{}]),
  envelope([item(' ')]),
  envelope([{ ...item('a'), workflowId: 9 }]),
  envelope([item('a'), item('a')]),
  { ...envelope([]), total: -1 },
  { ...envelope([]), total: 1.5 },
  { ...envelope([]), page: 0 },
  { ...envelope([]), pageSize: 101 },
  envelope([], 1),
])('rejects malformed/incomplete collections rather than publishing partial authorization: %j', async (payload) => {
  request.mockResolvedValue(payload);
  await expect(readTaskEscortWorkflows('97')).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});

it.each(['duplicate', 'total-changed', 'wrong-page', 'short-page'])(
  'rejects inconsistent later page: %s',
  async (kind) => {
    request.mockResolvedValueOnce(
      envelope(
        Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
        101,
      ),
    );
    request.mockResolvedValueOnce(
      envelope(
        kind === 'short-page' ? [] : [item(kind === 'duplicate' ? 'wf-0' : 'new')],
        kind === 'total-changed' ? 102 : 101,
        kind === 'wrong-page' ? 1 : 2,
      ),
    );
    await expect(readTaskEscortWorkflows('97')).rejects.toThrow();
    expect(request).toHaveBeenCalledTimes(2);
  },
);

it('preserves empty lists and unknown metrics without falling back to legacy or demo data', async () => {
  request.mockResolvedValueOnce(envelope([]));
  await expect(readTaskEscortWorkflows('97')).resolves.toEqual([]);
  request.mockResolvedValueOnce(envelope([{ ...item('a'), title: '', run_count: 5, last_status: 'ok' }]));
  await expect(readTaskEscortWorkflows('97')).resolves.toEqual([
    { id: 'a', title: 'a', runCount: null, ownerId: null, lastStatus: null },
  ]);
});

it.each(['403 forbidden', '503 unavailable'])(
  'propagates first or subsequent page failure with no fallback: %s',
  async (message) => {
    request.mockRejectedValueOnce(new Error(message));
    await expect(readTaskEscortWorkflows('97')).rejects.toThrow(message);
    request.mockResolvedValueOnce(
      envelope(
        Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
        101,
      ),
    );
    request.mockRejectedValueOnce(new Error(message));
    await expect(readTaskEscortWorkflows('97')).rejects.toThrow(message);
    expect(request.mock.calls.every(([url]) => url === '/api/workflows/space-accessible')).toBe(true);
  },
);

it('stops before another page even if transport ignores cancellation', async () => {
  const controller = new AbortController();
  request.mockImplementationOnce(async () => {
    controller.abort();
    return envelope(
      Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
      101,
    ) as any;
  });
  await expect(readTaskEscortWorkflows('97', controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  expect(request).toHaveBeenCalledTimes(1);
  request.mockClear();
  await expect(readTaskEscortWorkflows('97', controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  expect(request).not.toHaveBeenCalled();
});

it('does not request a global collection when space is missing', async () => {
  await expect(readTaskEscortWorkflows('')).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

it.each([
  undefined,
  null,
  '',
  'a'.repeat(63),
  'a'.repeat(65),
  'A'.repeat(64),
  'g'.repeat(64),
  'a'.repeat(64) + '\n',
  123,
])('rejects a missing or malformed first-page revision, even for an empty collection: %j', async (revision) => {
  request.mockResolvedValueOnce({ ...envelope([]), revision });
  await expect(readTaskEscortWorkflows('97')).rejects.toThrow();
  expect(request).toHaveBeenCalledTimes(1);
});

it.each([undefined, '', 'A'.repeat(64), 'b'.repeat(64)])(
  'rejects a missing, invalid or changed later-page revision: %j',
  async (revision) => {
    request.mockResolvedValueOnce(
      envelope(
        Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
        101,
      ),
    );
    request.mockResolvedValueOnce({ ...envelope([item('last-page')], 101, 2), revision });
    await expect(readTaskEscortWorkflows('97')).rejects.toThrow();
    expect(request).toHaveBeenCalledTimes(2);
  },
);

it('pins the first revision on every later page, not just the second page', async () => {
  request.mockResolvedValueOnce(
    envelope(
      Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
      201,
    ),
  );
  request.mockResolvedValueOnce(
    envelope(
      Array.from({ length: 100 }, (_, i) => item(`wf-${i + 100}`)),
      201,
      2,
    ),
  );
  request.mockResolvedValueOnce(envelope([item('last-page')], 201, 3));
  await expect(readTaskEscortWorkflows('97')).resolves.toHaveLength(201);
  expect(request.mock.calls.map(([, options]) => options?.params)).toEqual([
    { spaceId: '97', page: 1, pageSize: 100 },
    { spaceId: '97', page: 2, pageSize: 100, revision: REVISION },
    { spaceId: '97', page: 3, pageSize: 100, revision: REVISION },
  ]);
});
