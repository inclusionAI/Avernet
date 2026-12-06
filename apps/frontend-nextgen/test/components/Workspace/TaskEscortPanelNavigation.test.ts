/** @jest-environment jsdom */
import { useTaskEscortPanelNavigation } from '@/components/Workspace/TaskEscortPanel/useTaskEscortPanelNavigation';
import { act, renderHook } from '@testing-library/react';
import type { Transition } from 'history';

it('pushes canonical explicit run destinations, not duplicate entries or inherited editor selection', () => {
  const { result } = renderHook(() => useTaskEscortPanelNavigation('human:bot:session'));
  const listen = jest.fn();
  result.current.history.listen(listen);
  const run = { workflowId: 'flow / a', runId: 'run ? a' };
  const arrived = jest.fn();
  act(() => result.current.openRun(run, arrived));
  const query = new URLSearchParams(result.current.history.location.search);
  expect(Object.fromEntries(query)).toEqual({
    view: 'runs',
    tab: 'overview',
    workflowId: 'flow / a',
    runId: 'run ? a',
  });
  // The workspace can retain selection or reorder query keys while viewing the same run.
  act(() => result.current.history.replace(`?nodeId=selected&${query.toString()}`));
  listen.mockClear();
  act(() => result.current.openRun(run, arrived));
  expect(listen).not.toHaveBeenCalled();
  expect(arrived).toHaveBeenCalledTimes(2);
  act(() =>
    result.current.history.push(
      '/evolution-factory/task-escort?view=editor&workflowId=old&nodeId=old&productNavigation=1',
    ),
  );
  act(() => result.current.openRun({ workflowId: 'next', runId: 'next-run' }, arrived));
  expect(Object.fromEntries(new URLSearchParams(result.current.history.location.search))).toEqual({
    view: 'runs',
    tab: 'overview',
    workflowId: 'next',
    runId: 'next-run',
  });
});

it('uses existing history.block and supersedes pending close instead of unexpectedly closing after run navigation', () => {
  const { result } = renderHook(() => useTaskEscortPanelNavigation('a'));
  let retry: (() => void) | undefined;
  const unblock = result.current.history.block((transition) => {
    retry = transition.retry;
  });
  const closed = jest.fn();
  const arrived = jest.fn();
  act(() => result.current.requestClose(closed));
  act(() => result.current.openRun({ workflowId: 'flow', runId: 'run' }, arrived));
  expect(arrived).not.toHaveBeenCalled();
  expect(result.current.history.location.search).toBe('');
  expect(closed).not.toHaveBeenCalled();
  act(() => {
    unblock();
    retry!();
  });
  expect(result.current.history.location.search).toContain('runId=run');
  expect(arrived).toHaveBeenCalledTimes(1);
  expect(closed).not.toHaveBeenCalled();
});

it('does not apply a cancelled card request when the editor navigates independently to the same URL', () => {
  const { result } = renderHook(() => useTaskEscortPanelNavigation('a'));
  const { history, openRun } = result.current;
  const block = jest.fn<void, [Transition]>();
  const unblock = history.block(block);
  const arrived = jest.fn();
  act(() => openRun({ workflowId: 'flow', runId: 'run' }, arrived));
  const [blocked] = block.mock.calls[0];
  expect(arrived).not.toHaveBeenCalled();
  // Cancel drops the retry. Navigating to an identical URL later is not consent to that request.
  unblock();
  act(() => history.push(history.createHref(blocked.location)));
  expect(history.location.search).toContain('runId=run');
  expect(arrived).not.toHaveBeenCalled();
});

it('replaces memory history for scope changes and rejects stale close/open callbacks', () => {
  const { result, rerender } = renderHook(({ scope }) => useTaskEscortPanelNavigation(scope), {
    initialProps: { scope: 'a' },
  });
  const stale = result.current;
  const block = jest.fn<void, [Transition]>();
  const unblock = stale.history.block(block);
  const arrived = jest.fn();
  act(() => stale.openRun({ workflowId: 'old', runId: 'old' }, arrived));
  rerender({ scope: 'b' });
  const closed = jest.fn();
  unblock();
  act(() => block.mock.calls[0][0].retry());
  act(() => stale.openRun({ workflowId: 'stale', runId: 'stale' }, arrived));
  expect(arrived).not.toHaveBeenCalled();
  act(() => stale.requestClose(closed));
  expect(closed).not.toHaveBeenCalled();
  expect(result.current.history).not.toBe(stale.history);
  expect(result.current.history.location.search).toBe('');
});
