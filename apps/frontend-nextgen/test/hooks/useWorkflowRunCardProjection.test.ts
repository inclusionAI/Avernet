/** @jest-environment jsdom */
import { useWorkflowRunCard } from '@/hooks/useWorkflowRunCard';
import { useWorkflowRunProgress } from '@/hooks/useWorkflowRunCard/useWorkflowRunProgress';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn(), workflow: jest.fn() },
}));
const read = jest.mocked(overviewService.runDetail);
const snapshot = jest.mocked(overviewService.runSnapshot);
const options = {
  reference: { workflowId: 'w', runId: 'r' },
  authenticatedUserId: 'human_viewer',
  conversationKey: 'chat',
};
const detail = (status = 'running', r = 'r', version = -1) => ({
  run: mapOverviewDetailedRun({ flow_id: r, workflow_id: 'w', status, workflow_version: version, node_count: 2 }),
  nodes: [mapOverviewNode({ flow_id: r, node_id: 'actual', status, attempt: 2 })],
});
const dag = [{ id: 'absent', title: 'Historical only', dependsOn: ['actual'] }];
function pending<T>() {
  let finish!: (data: T) => void;
  const promise = new Promise<T>((resolve) => {
    finish = resolve;
  });
  return { promise, finish };
}
const flush = () =>
  act(async () => {
    await Promise.resolve();
  });
const tick = () =>
  act(async () => {
    jest.advanceTimersByTime(5000);
  });
beforeEach(() => {
  jest.useFakeTimers();
  jest.resetAllMocks();
});
afterEach(() => {
  jest.useRealTimers();
});

test('defers snapshot until verified detail, shares it across duplicate cards, never blocks or duplicates formal polling', async () => {
  const first = pending<ReturnType<typeof detail>>();
  const topology = pending<typeof dag>();
  read.mockReturnValueOnce(first.promise).mockResolvedValue(detail('succeeded'));
  snapshot.mockReturnValue(topology.promise);
  const one = renderHook(() => useWorkflowRunCard(options));
  const two = renderHook(() => useWorkflowRunCard(options));
  const drawer = renderHook(() => useWorkflowRunProgress({ ...options, scopeKey: 'drawer' }));
  expect(read).toHaveBeenCalledTimes(1);
  expect(snapshot).not.toHaveBeenCalled();
  await act(async () => first.finish(detail()));
  expect(one.result.current.projection).toMatchObject({
    hasSnapshot: false,
    nodes: [{ nodeId: 'actual', status: 'running' }],
  });
  expect(snapshot).toHaveBeenCalledTimes(1);
  expect(snapshot).toHaveBeenCalledWith('r', 'viewer', expect.any(AbortSignal));
  await tick();
  expect(drawer.result.current.data).toBe(one.result.current.data);
  expect(one.result.current.projection?.nodes[0].status).toBe('succeeded');
  one.unmount();
  expect(snapshot.mock.calls[0][2].aborted).toBe(false);
  await act(async () => topology.finish(dag));
  expect(two.result.current.projection?.nodes).toMatchObject([
    { status: null, nodeId: 'absent' },
    { status: 'succeeded' },
  ]);
  await tick();
  expect(read).toHaveBeenCalledTimes(2);
  expect(snapshot).toHaveBeenCalledTimes(1);
  two.unmount();
  expect(snapshot.mock.calls[0][2].aborted).toBe(true);
});

test.each([403, 404, 409, 503])(
  'snapshot failure %i leaves only actual nodes, without draft fallback or snapshot polling',
  async (status) => {
    read.mockResolvedValue(detail('waiting'));
    snapshot.mockRejectedValue({ status });
    const card = renderHook(() => useWorkflowRunCard(options));
    await flush();
    await tick();
    expect(card.result.current.projection).toMatchObject({
      hasSnapshot: false,
      nodes: [{ nodeId: 'actual', status: 'waiting', dependsOn: null }],
    });
    expect(card.result.current.error).toBeNull();
    expect(snapshot).toHaveBeenCalledTimes(1);
    expect(overviewService.workflow).not.toHaveBeenCalled();
  },
);

test.each(['caller', 'scope', 'run'])(
  'a late snapshot cannot cross %s even when another subscriber keeps its reader alive',
  async (change) => {
    read.mockImplementation(async (_w, r) => detail('waiting', r));
    const old = pending<typeof dag>();
    snapshot.mockReturnValueOnce(old.promise).mockResolvedValue([]);
    const keeper = renderHook(() => useWorkflowRunCard(options));
    const card = renderHook((props) => useWorkflowRunCard(props), { initialProps: options });
    await flush();
    expect(snapshot).toHaveBeenCalledTimes(1);
    card.rerender({
      ...options,
      authenticatedUserId: change === 'caller' ? 'other' : options.authenticatedUserId,
      conversationKey: change === 'scope' ? 'other-chat' : 'chat',
      reference: { workflowId: 'w', runId: change === 'run' ? 'new' : 'r' },
    });
    expect(card.result.current.projection?.hasSnapshot).toBeFalsy();
    await flush();
    expect(snapshot).toHaveBeenCalledTimes(2);
    await act(async () => old.finish(dag));
    expect(keeper.result.current.projection?.nodes[0].nodeId).toBe('absent');
    expect(card.result.current.projection?.nodes.map((n) => n.nodeId)).toEqual(['actual']);
  },
);

test('loss of run access discards topology; a later authorized retry needs a fresh snapshot', async () => {
  read
    .mockResolvedValueOnce(detail())
    .mockRejectedValueOnce({ status: 403, message: 'denied' })
    .mockResolvedValue(detail());
  snapshot.mockResolvedValueOnce(dag).mockRejectedValueOnce({ status: 404 });
  const card = renderHook(() => useWorkflowRunCard(options));
  await flush();
  expect(card.result.current.projection?.hasSnapshot).toBe(true);
  await tick();
  expect(card.result.current.projection).toBeNull();
  expect(snapshot.mock.calls[0][2].aborted).toBe(true);
  await act(async () => card.result.current.retry());
  expect(snapshot).toHaveBeenCalledTimes(2);
  expect(card.result.current.projection?.nodes).toMatchObject([{ nodeId: 'actual' }]);
});

test('no identity or rejected run detail never starts a snapshot read', async () => {
  read.mockRejectedValue({ status: 404 });
  const card = renderHook((props) => useWorkflowRunCard(props), {
    initialProps: { ...options, authenticatedUserId: 'bot:owner' },
  });
  await flush();
  expect(read).not.toHaveBeenCalled();
  card.rerender(options);
  await flush();
  expect(card.result.current.projection).toBeNull();
  expect(snapshot).not.toHaveBeenCalled();
});

test('a missing conversation scope cannot start either read', async () => {
  const card = renderHook(() => useWorkflowRunCard({ ...options, conversationKey: ' ' }));
  await flush();
  expect(card.result.current.canRead).toBe(false);
  expect(card.result.current.projection).toBeNull();
  expect(read).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
});

test('discards a late topology when a refreshed binding reports another run version', async () => {
  read.mockResolvedValueOnce(detail('running', 'r', 2)).mockResolvedValueOnce(detail('running', 'r', 3));
  const old = pending<typeof dag>();
  snapshot.mockReturnValueOnce(old.promise).mockRejectedValueOnce({ status: 409 });
  const card = renderHook(() => useWorkflowRunCard(options));
  await flush();
  await tick();
  expect(snapshot).toHaveBeenCalledTimes(2);
  expect(snapshot.mock.calls[0][2].aborted).toBe(true);
  await act(async () => old.finish(dag));
  expect(card.result.current.data?.run.version).toBe(3);
  expect(card.result.current.projection).toMatchObject({ hasSnapshot: false, nodes: [{ nodeId: 'actual' }] });
  expect(overviewService.workflow).not.toHaveBeenCalled();
});

test('read-only history without identity or scope keeps its identity error, never requests even on retry', async () => {
  const card = renderHook(
    ({ viewer }: { viewer: string | null }) =>
      useWorkflowRunCard({ ...options, authenticatedUserId: viewer, conversationKey: '' }),
    { initialProps: { viewer: null as string | null } },
  );
  expect(card.result.current).toMatchObject({
    canRead: false,
    loading: false,
    error: expect.stringMatching(/身份/),
    projection: null,
  });
  await act(async () => card.result.current.retry());
  card.rerender({ viewer: 'alice' });
  expect(card.result.current).toMatchObject({ canRead: false, error: expect.stringMatching(/作用域/) });
  expect(read).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
});
