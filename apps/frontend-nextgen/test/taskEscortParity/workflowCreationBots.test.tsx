/** @jest-environment jsdom */
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useWorkflowCreationBots } from '@/hooks/taskEscortParity/useWorkflowCreationBots';
import { listBotInventory } from '@/services/backendApi/bots/botController';
import type { BackendApiPage, BackendUnknownRecord } from '@/services/backendApi/types';
import { readWorkflowCreationBots } from '@/services/taskEscortParity/workflowCreationBotService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/backendApi/bots/botController', () => ({ listBotInventory: jest.fn() }));
// Keep the real workshop mapper/runtime policy without loading unrelated template HTTP clients.
jest.mock('@/services/botWorkshop/agentCodingTemplateService', () => ({
  getBcnCapability: jest.fn(),
  getServiceBotCapability: jest.fn(),
}));
const inventory = jest.mocked(listBotInventory);
const bot = (id: string, fields: BackendUnknownRecord = {}): BackendUnknownRecord => ({
  bot_id: id,
  card_id: `card:${id}`,
  bot_name: `Name ${id}`,
  engine: 'openclaw',
  bot_type: 'personal',
  space: { space_id: 'space-a', kind: 'team' },
  ...fields,
});
const response = (items: BackendUnknownRecord[], total: number, fields: BackendApiPage<BackendUnknownRecord> = {}) => ({
  code: 200000,
  data: { items, total, ...fields },
});
const makeContext = (patch: Partial<TaskEscortParityContext> = {}): TaskEscortParityContext => ({
  scopeKey: 'opaque-scope-not-a-space-id',
  ready: false,
  creationReady: true,
  userId: 'user-a',
  spaceId: 'space-a',
  workflowId: '',
  workflow: null,
  query: {},
  navigate: jest.fn(),
  refreshWorkflows: jest.fn(),
  ...patch,
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
const read = (signal = new AbortController().signal) => readWorkflowCreationBots('space-a', 'user-a', signal);
beforeEach(() => inventory.mockReset());

describe('workflow creation Bot inventory service', () => {
  it('uses explicit caller/space/signal, workshop visibility and real bot IDs rather than publication cards', async () => {
    inventory.mockResolvedValue(
      response(
        [
          bot('shared', { card_id: 'publication:1' }),
          bot('shared', { card_id: 'publication:2', bot_name: 'Second publication' }),
          bot('coding', { engine: 'aicoding' }),
          bot('hermes', { engine: 'hermes' }),
          bot('hidden', { engine: 'moltis' }),
          bot('unknown', { engine: 'not-supported' }),
          bot('other', { space: { space_id: 'space-b' } }),
          bot('top-level-other', { space_id: 'space-b' }),
          bot('conflicting', { space_id: 'space-a', space: { space_id: 'space-b' } }),
          bot('legacy', { space: null, owner_entity_id: 'personal-owner-not-space-a' }),
        ],
        10,
      ),
    );
    const signal = new AbortController().signal;
    await expect(read(signal)).resolves.toEqual([
      { id: 'shared', name: 'Name shared' },
      { id: 'coding', name: 'Name coding' },
      { id: 'hermes', name: 'Name hermes' },
      { id: 'legacy', name: 'Name legacy' },
    ]);
    expect(inventory).toHaveBeenCalledTimes(1);
    expect(inventory).toHaveBeenCalledWith({ user_id: 'user-a', page: 1, page_size: 100 }, 'space-a', signal);
  });

  it.each([42, Number.MAX_SAFE_INTEGER])('accepts matching safe numeric space IDs (%s)', async (spaceId) => {
    inventory.mockResolvedValue(
      response(
        [
          bot('matching', { space_id: spaceId, space: null }),
          bot('nested', { space: { space_id: spaceId } }),
          bot('other', { space_id: 43, space: null }),
          bot('conflicting', { space_id: spaceId, space: { space_id: 'other-space' } }),
        ],
        4,
      ),
    );
    await expect(readWorkflowCreationBots(String(spaceId), 'user-a', new AbortController().signal)).resolves.toEqual([
      { id: 'matching', name: 'Name matching' },
      { id: 'nested', name: 'Name nested' },
    ]);
  });

  it.each([0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1, Infinity, NaN])(
    'rejects invalid numeric space IDs without rounding (%s)',
    async (spaceId) => {
      inventory.mockResolvedValue(response([bot('bad', { space_id: spaceId, space: null })], 1));
      await expect(read()).rejects.toThrow();
    },
  );

  it('loads every total-counted raw page even when the first page has no visible options', async () => {
    const hidden = Array.from({ length: 100 }, (_, index) => bot(`hidden-${index}`, { engine: 'moltis' }));
    inventory.mockResolvedValueOnce(response(hidden, 101)).mockResolvedValueOnce(response([bot('last')], 101));
    await expect(read()).resolves.toEqual([{ id: 'last', name: 'Name last' }]);
    expect(inventory.mock.calls.map(([params]) => params?.page)).toEqual([1, 2]);
  });

  it('counts publication cards before deduplication across pages and accepts authoritative hasMore', async () => {
    inventory
      .mockResolvedValueOnce({
        data: {
          items: [bot('same', { card_id: 'publication:1' })],
          page: 1,
          page_size: 100,
          hasMore: true,
        },
      })
      .mockResolvedValueOnce({
        data: {
          items: [bot('same', { card_id: 'publication:2' }), bot('new')],
          page: 2,
          pageSize: 100,
          hasMore: false,
        },
      });
    await expect(read()).resolves.toEqual([
      { id: 'same', name: 'Name same' },
      { id: 'new', name: 'Name new' },
    ]);
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('uses total raw cards rather than distinct options to finish a paginated inventory', async () => {
    inventory
      .mockResolvedValueOnce(
        response([bot('same', { card_id: 'publication:1' }), bot('same', { card_id: 'publication:2' })], 3),
      )
      .mockResolvedValueOnce(response([bot('last')], 3));
    await expect(read()).resolves.toEqual([
      { id: 'same', name: 'Name same' },
      { id: 'last', name: 'Name last' },
    ]);
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('returns a genuine empty inventory without any fallback', async () => {
    inventory.mockResolvedValue(response([], 0));
    await expect(read()).resolves.toEqual([]);
    expect(inventory).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['', 'user-a'],
    ['  ', 'user-a'],
    ['space-a', ''],
    ['space-a', ' \t '],
    ['space\na', 'user-a'],
    ['space-a', 'user\u0000a'],
    ['*', 'user-a'],
    ['space-a', '*'],
    ['space-a', 'user?'],
    ['space-a', 'user\u007fa'],
    ['space-a', 'user\u200ba'],
    ['space\u200da', 'user-a'],
    ['space-a', 'user\u202ea'],
    ['space-a', 'user\u2028a'],
    ['space-a', 'me'],
    ['space-a', 'human_'],
    ['space-a', 'user_id:'],
  ])('rejects invalid space/caller before any IO (%p, %p)', async (spaceId, userId) => {
    await expect(readWorkflowCreationBots(spaceId, userId, new AbortController().signal)).rejects.toThrow();
    expect(inventory).not.toHaveBeenCalled();
  });

  it.each([
    null,
    {},
    { data: null },
    { data: { total: 0 } },
    { data: { items: {}, total: 0 } },
    { data: { items: [], total: -1 } },
    { data: { items: [], total: 1.5 } },
    { data: { items: [], total: '0' } },
    { data: { items: [] } },
    { data: { items: [], hasMore: 'false' } },
    response([], 0, { page: 2 }),
    response([], 0, { page_size: 0 }),
    response([], 0, { pageSize: 20, page_size: 100 }),
    response([], 1),
    response([bot('a')], 0),
    response([], 0, { hasMore: true }),
    response([bot('a')], 2, { hasMore: false }),
    { data: { items: [null], total: 1 } },
    response([{}], 1),
    response([bot('*')], 1),
    response([bot('a', { space: { space_id: Number.MAX_SAFE_INTEGER + 1 } })], 1),
    response([bot('a\u200bb')], 1),
    { code: 403000, message: 'private upstream body', data: { items: [], total: 0 } },
  ])('rejects malformed or contradictory inventory evidence: %p', async (value) => {
    inventory.mockResolvedValue(value as Awaited<ReturnType<typeof listBotInventory>>);
    await expect(read()).rejects.toThrow();
    expect(inventory).toHaveBeenCalledTimes(1);
  });

  it('rejects drifting totals without returning the partially accumulated options', async () => {
    inventory.mockResolvedValueOnce(response([bot('a')], 2)).mockResolvedValueOnce(response([bot('b')], 3));
    await expect(read()).rejects.toThrow();
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('rejects repeated raw pages instead of hanging or confusing duplicate publication cards with progress', async () => {
    const page = { data: { items: [bot('same')], hasMore: true } };
    inventory.mockResolvedValue(page);
    await expect(read()).rejects.toThrow();
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('recognizes repeated cards as a loop even if publication display metadata changes', async () => {
    inventory
      .mockResolvedValueOnce({
        data: {
          items: [bot('same', { publish: { id: 12, status: 'BUILDING' } })],
          hasMore: true,
        },
      })
      .mockResolvedValue({
        data: {
          items: [bot('same', { publish: { id: 12, status: 'SUCCESS' } })],
          hasMore: true,
        },
      });
    await expect(read()).rejects.toThrow();
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('rejects a repeated page number even if cards change', async () => {
    inventory
      .mockResolvedValueOnce(response([bot('a')], 2, { page: 1 }))
      .mockResolvedValueOnce(response([bot('b')], 2, { page: 1 }));
    await expect(read()).rejects.toThrow();
    expect(inventory).toHaveBeenCalledTimes(2);
  });

  it('propagates cancellation before IO and between pages', async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(read(controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
    expect(inventory).not.toHaveBeenCalled();
    const active = new AbortController();
    inventory.mockImplementationOnce(async () => {
      active.abort();
      return response([bot('a')], 2);
    });
    await expect(read(active.signal)).rejects.toMatchObject({ name: 'AbortError' });
    expect(inventory).toHaveBeenCalledTimes(1);
  });

  it.each([
    { status: 401, expectedMessage: /登录/ },
    { status: 403, expectedMessage: /权限|管理员/ },
    { status: 500, expectedMessage: /读取失败.*重试/ },
  ])('reports a safe actionable error rather than upstream body ($status)', async ({ status, expectedMessage }) => {
    inventory.mockRejectedValue(Object.assign(new Error('private upstream body'), { status }));
    await expect(read()).rejects.not.toThrow(/private upstream body/);
    await expect(read()).rejects.toThrow(expectedMessage);
  });
});

describe('workflow creation Bot options hook', () => {
  it('loads without an existing workflow, exposing loading and then ready options', async () => {
    const pending = deferred<Awaited<ReturnType<typeof listBotInventory>>>();
    inventory.mockReturnValue(pending.promise);
    const { result } = renderHook(() => useWorkflowCreationBots(makeContext()));
    expect(result.current).toMatchObject({ options: [], loading: true, error: undefined, ready: false });
    await act(async () => pending.resolve(response([bot('a')], 1)));
    expect(result.current).toMatchObject({ options: [{ id: 'a', name: 'Name a' }], loading: false, ready: true });
  });

  it.each([
    { creationReady: false, ready: true },
    { creationReady: false },
    { userId: undefined },
    { userId: '  ' },
    { spaceId: undefined },
    { spaceId: '' },
    { spaceId: '  ' },
  ])('requires the creation gate and explicit nonempty user/space, never parsing scopeKey: %p', async (patch) => {
    const { result } = renderHook(() => useWorkflowCreationBots(makeContext(patch)));
    expect(result.current).toMatchObject({ options: [], loading: false, error: undefined, ready: false });
    act(() => result.current.retry());
    expect(inventory).not.toHaveBeenCalled();
  });

  it('preserves the ready fallback for legacy contexts but ignores selected workflow changes', async () => {
    inventory.mockResolvedValue(response([bot('a')], 1));
    const ctx = makeContext({ creationReady: undefined, ready: true, workflowId: 'selected' });
    const { result, rerender } = renderHook(({ context }) => useWorkflowCreationBots(context), {
      initialProps: { context: ctx },
    });
    await waitFor(() => expect(result.current.ready).toBe(true));
    rerender({ context: { ...ctx, workflowId: 'other-workflow' } });
    expect(result.current.options).toEqual([{ id: 'a', name: 'Name a' }]);
    expect(inventory).toHaveBeenCalledTimes(1);
  });

  it('distinguishes a complete empty inventory from loading or failure', async () => {
    inventory.mockResolvedValue(response([], 0));
    const { result } = renderHook(() => useWorkflowCreationBots(makeContext()));
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current).toMatchObject({ options: [], loading: false, error: undefined });
  });

  it('fails closed on later-page failure and retries the complete scoped read', async () => {
    inventory
      .mockResolvedValueOnce(response([bot('partial')], 2))
      .mockRejectedValueOnce(new Error('private upstream body'))
      .mockResolvedValueOnce(response([bot('retry')], 1));
    const { result } = renderHook(() => useWorkflowCreationBots(makeContext()));
    await waitFor(() => expect(result.current.error).toBeDefined());
    expect(result.current).toMatchObject({ options: [], loading: false, ready: false });
    expect(result.current.error).not.toContain('private upstream body');
    act(() => result.current.retry());
    expect(result.current).toMatchObject({ options: [], loading: true, error: undefined, ready: false });
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.options).toEqual([{ id: 'retry', name: 'Name retry' }]);
    expect(inventory.mock.calls.map(([params]) => params?.page)).toEqual([1, 2, 1]);
  });

  it.each([{ userId: 'user-b' }, { spaceId: 'space-b' }])(
    'clears old options in the same render when identity changes with an unchanged scopeKey: %p',
    async (patch) => {
      inventory.mockResolvedValueOnce(response([bot('old')], 1));
      const next = deferred<Awaited<ReturnType<typeof listBotInventory>>>();
      inventory.mockReturnValueOnce(next.promise);
      const snapshots: ReturnType<typeof useWorkflowCreationBots>[] = [];
      const { result, rerender } = renderHook(
        ({ context }) => {
          const value = useWorkflowCreationBots(context);
          snapshots.push(value);
          return value;
        },
        { initialProps: { context: makeContext() } },
      );
      await waitFor(() => expect(result.current.ready).toBe(true));
      snapshots.length = 0;
      rerender({ context: makeContext(patch) });
      expect(snapshots[0]).toMatchObject({ options: [], loading: true, error: undefined, ready: false });
      const signal = inventory.mock.calls[0][2];
      expect(signal?.aborted).toBe(true);
      expect(inventory.mock.calls[1][0]?.user_id).toBe(patch.userId ?? 'user-a');
      expect(inventory.mock.calls[1][1]).toBe(patch.spaceId ?? 'space-a');
      await act(async () =>
        next.resolve(response([bot('new', { space: { space_id: patch.spaceId ?? 'space-a' } })], 1)),
      );
      expect(result.current.options).toEqual([{ id: 'new', name: 'Name new' }]);
    },
  );

  it.each(['success', 'failure'])('aborts switched scopes and ignores a stale late %s', async (outcome) => {
    const old = deferred<Awaited<ReturnType<typeof listBotInventory>>>();
    inventory.mockReturnValueOnce(old.promise).mockResolvedValueOnce(response([bot('current')], 1));
    const { result, rerender, unmount } = renderHook(({ context }) => useWorkflowCreationBots(context), {
      initialProps: { context: makeContext() },
    });
    rerender({ context: makeContext({ userId: 'user-b' }) });
    expect(inventory.mock.calls[0][2]?.aborted).toBe(true);
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      if (outcome === 'success') old.resolve(response([bot('stale')], 1));
      else old.reject(new Error('stale private error'));
    });
    expect(result.current.options).toEqual([{ id: 'current', name: 'Name current' }]);
    expect(result.current.error).toBeUndefined();
    unmount();
    expect(inventory.mock.calls[1][2]?.aborted).toBe(true);
  });

  it('clears completed options synchronously when creation readiness is lost', async () => {
    inventory.mockResolvedValue(response([bot('a')], 1));
    const { result, rerender } = renderHook(({ context }) => useWorkflowCreationBots(context), {
      initialProps: { context: makeContext() },
    });
    await waitFor(() => expect(result.current.ready).toBe(true));
    rerender({ context: makeContext({ creationReady: false }) });
    expect(result.current).toMatchObject({ options: [], loading: false, error: undefined, ready: false });
    act(() => result.current.retry());
    expect(inventory).toHaveBeenCalledTimes(1);
  });
});
