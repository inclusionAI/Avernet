/** @jest-environment jsdom */
import { useWorkflowRunCard } from '@/hooks/useWorkflowRunCard';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/overviewService', () => ({ overviewService: { runDetail: jest.fn() } }));
const read = overviewService.runDetail as jest.Mock;
const ref = { workflowId: 'wf', runId: 'r1' };
const detail = (status: string, id = 'r1') => ({ run: { id, workflowId: 'wf', status }, nodes: [] });
const flush = () =>
  act(async () => {
    await Promise.resolve();
  });
const tick = (ms = 5000) =>
  act(async () => {
    jest.advanceTimersByTime(ms);
    await Promise.resolve();
  });
const options = { reference: ref, authenticatedUserId: 'signed-in-user', conversationKey: 'session-1' };

beforeEach(() => {
  jest.useFakeTimers();
  read.mockReset();
});
afterEach(() => {
  jest.useRealTimers();
});

test('uses authenticated caller only; missing identity never requests', async () => {
  read.mockResolvedValue(detail('succeeded'));
  const { rerender, result } = renderHook(({ user }) => useWorkflowRunCard({ ...options, authenticatedUserId: user }), {
    initialProps: { user: null as string | null },
  });
  await flush();
  expect(read).not.toHaveBeenCalled();
  expect(result.current.error).toMatch(/身份/);
  rerender({ user: 'signed-in-user' });
  await flush();
  expect(read).toHaveBeenCalledWith('wf', 'r1', { user_id: 'signed-in-user' }, expect.any(AbortSignal));
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);
});

test('polls known active states serially and stops at terminal', async () => {
  let finish!: (value: unknown) => void;
  read
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValueOnce(detail('waiting'))
    .mockResolvedValueOnce(detail('succeeded'));
  const { result } = renderHook(() => useWorkflowRunCard(options));
  await tick(30_000);
  expect(read).toHaveBeenCalledTimes(1);
  act(() => result.current.retry());
  expect(read).toHaveBeenCalledTimes(1);
  await act(async () => finish(detail('running')));
  await tick();
  expect(read).toHaveBeenCalledTimes(2);
  await tick();
  expect(result.current.data?.run.status).toBe('succeeded');
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(3);
});

test.each([401, 403, 404, 500])(
  'failed refresh (%s) stops auto reads, preserves evidence as stale, supports explicit retry',
  async (status) => {
    read
      .mockResolvedValueOnce(detail('running'))
      .mockRejectedValueOnce({ status, message: 'read failed' })
      .mockResolvedValue(detail('failed'));
    const { result } = renderHook(() => useWorkflowRunCard(options));
    await flush();
    await tick();
    expect(result.current.error).toBe('read failed');
    // Permission/missing-resource failures must discard formerly authorized evidence.
    expect(result.current.data?.run.status).toBe(status < 500 ? undefined : 'running');
    await tick(60_000);
    expect(read).toHaveBeenCalledTimes(2);
    await act(async () => result.current.retry());
    expect(result.current.data?.run.status).toBe('failed');
  },
);

test.each(['conversationKey', 'authenticatedUserId', 'runId'])(
  'isolates old responses on %s change and aborts on unmount',
  async (field) => {
    let finish!: (value: unknown) => void;
    read
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValue(detail('succeeded', 'r2'));
    const { result, rerender, unmount } = renderHook(
      ({ key, user, runId }) =>
        useWorkflowRunCard({ reference: { ...ref, runId }, conversationKey: key, authenticatedUserId: user }),
      { initialProps: { key: 's1', user: 'u1', runId: 'r1' } },
    );
    await flush();
    const firstSignal = read.mock.calls[0][3] as AbortSignal;
    rerender({
      key: field === 'conversationKey' ? 's2' : 's1',
      user: field === 'authenticatedUserId' ? 'u2' : 'u1',
      runId: field === 'runId' ? 'r2' : 'r1',
    });
    expect(firstSignal.aborted).toBe(true);
    expect(result.current.data).toBeNull();
    await flush();
    await act(async () => finish(detail('running')));
    expect(result.current.data?.run.id).toBe('r2');
    unmount();
    await tick(60_000);
    expect(read).toHaveBeenCalledTimes(2);
  },
);

test('unknown status does not guess a polling lifecycle', async () => {
  read.mockResolvedValue(detail('new-unknown-status'));
  renderHook(() => useWorkflowRunCard(options));
  await flush();
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);
});

test('unmount aborts a pending request and ignores a late response', async () => {
  let finish!: (value: unknown) => void;
  read.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  const { unmount } = renderHook(() => useWorkflowRunCard(options));
  await flush();
  const signal = read.mock.calls[0][3] as AbortSignal;
  unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => finish(detail('running')));
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);
});

// The formal drawer does not poll: it observes the card's single reader.
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useTaskEscortRunDetail } from '@/hooks/taskEscortParity/useTaskEscortRunDetail';
const context = {
  ready: true,
  scopeKey: 'drawer',
  userId: 'signed-in-user',
  workflowId: 'wf',
} as TaskEscortParityContext;

test('a missing historical run shares the inline error and explicit retry between card and detail', async () => {
  read
    .mockRejectedValueOnce({ status: 404, data: { error: 'Run not found', code: 'NOT_FOUND' } })
    .mockResolvedValueOnce(detail('succeeded'));
  const card = renderHook(() => useWorkflowRunCard(options));
  await flush();
  const drawer = renderHook(() => useTaskEscortRunDetail(context, 'r1'));
  expect(card.result.current.error).toBe('未找到这次工作流的运行记录。');
  expect(drawer.result.current.error).toBe(card.result.current.error);
  expect(card.result.current.data).toBeNull();
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);

  await act(async () => drawer.result.current.refresh());
  expect(read).toHaveBeenCalledTimes(2);
  expect(card.result.current.error).toBeNull();
  expect(drawer.result.current.error).toBeNull();
  expect(card.result.current.data?.run.status).toBe('succeeded');
  expect(drawer.result.current.data).toBe(card.result.current.data);
});

test.each([
  [404, 'Workflow not found'],
  [500, 'Run not found'],
] as const)('preserves other run read errors (%s: %s)', async (status, error) => {
  read.mockRejectedValueOnce({ status, data: { error, code: 'NOT_FOUND' } });
  const { result } = renderHook(() => useWorkflowRunCard(options));
  await flush();
  expect(result.current.error).toBe(error);
});

test('formal detail shares in-flight/cache, receives polling updates, and manual refresh updates both readers', async () => {
  let finish!: (value: unknown) => void;
  read
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValueOnce(detail('waiting'))
    .mockResolvedValueOnce(detail('succeeded'));
  const card = renderHook(() => useWorkflowRunCard(options));
  const drawer = renderHook(() => useTaskEscortRunDetail(context, 'r1'));
  await flush();
  expect(read).toHaveBeenCalledTimes(1);
  await act(async () => finish(detail('running')));
  expect(card.result.current.data).toBe(drawer.result.current.data);
  await tick();
  expect(read).toHaveBeenCalledTimes(2);
  expect(drawer.result.current.data?.run.status).toBe('waiting');
  await act(async () => drawer.result.current.refresh());
  expect(read).toHaveBeenCalledTimes(3);
  expect(card.result.current.data?.run.status).toBe('succeeded');
  expect(card.result.current.data).toBe(drawer.result.current.data);
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(3);
});

test('opening detail after card read reuses evidence, and closing the last polling consumer stops timer without breaking detail', async () => {
  read.mockResolvedValue(detail('running'));
  const card = renderHook(() => useWorkflowRunCard(options));
  await flush();
  const drawer = renderHook(() => useTaskEscortRunDetail(context, 'r1'));
  await flush();
  expect(read).toHaveBeenCalledTimes(1);
  expect(drawer.result.current.data?.run.status).toBe('running');
  card.unmount();
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);
  await act(async () => drawer.result.current.refresh());
  expect(read).toHaveBeenCalledTimes(2);
});

test('formal detail alone remains manual, and a different caller never shares cached evidence', async () => {
  read.mockResolvedValue(detail('running'));
  const drawer = renderHook(() => useTaskEscortRunDetail(context, 'r1'));
  await flush();
  await tick(60_000);
  expect(read).toHaveBeenCalledTimes(1);
  const card = renderHook(() => useWorkflowRunCard({ ...options, authenticatedUserId: 'another-user' }));
  await flush();
  expect(read).toHaveBeenCalledTimes(2);
  expect(read.mock.calls[1][2]).toEqual({ user_id: 'another-user' });
  drawer.unmount();
  card.unmount();
});

test.each(['', 'me', 'bot:owner'])(
  'does not treat placeholder/Bot %s as an authenticated Human caller',
  async (user) => {
    const { result } = renderHook(() => useWorkflowRunCard({ ...options, authenticatedUserId: user }));
    await flush();
    expect(read).not.toHaveBeenCalled();
    expect(result.current.canRead).toBe(false);
  },
);

test('normalizes authenticated Human encodings for shared formal detail caller identity', async () => {
  read.mockResolvedValue(detail('succeeded'));
  renderHook(() => useWorkflowRunCard({ ...options, authenticatedUserId: 'human_signed-in-user' }));
  await flush();
  renderHook(() => useTaskEscortRunDetail(context, 'r1'));
  await flush();
  expect(read).toHaveBeenCalledTimes(1);
  expect(read.mock.calls[0][2]).toEqual({ user_id: 'signed-in-user' });
});
