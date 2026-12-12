/** @jest-environment jsdom */
import { notifySuccess } from '@/components/ui/notify';
import { useRunActions } from '@/hooks/taskEscortParity/useRunActions';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { runActionsController } from '@/services/backendApi/harnessFlow/runActionsController';
import { createRunActionsService, runActionsService } from '@/services/taskEscortParity/runActionsService';
import { act, renderHook } from '@testing-library/react';
import { actionContext, actionRun as run, actionScope as scope, analysisReceipt, diagnosisReceipt, rerunReceipt, deferred } from './runActionFixtures';

jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
// Hook, session guard and createRunActionsService are real. Only the transport controller is replaced.
jest.mock('@/services/backendApi/harnessFlow/runActionsController', () => ({ runActionsController: {
  capabilities: jest.fn(), eligibleBots: jest.fn(), analyze: jest.fn(), analysisResult: jest.fn(),
  analysisProgress: jest.fn(), diagnose: jest.fn(), diagnosis: jest.fn(), rerun: jest.fn(),
  deleteRun: jest.fn(), approvals: jest.fn(),
} }));
const controller = jest.mocked(runActionsController);
const capabilities = { flowId: run.id, workflowId: 'wf', canView: true, canAnalyze: true,
  canAutoHeal: true, canRerun: true, canDelete: true, reasons: {} };
const deletion = { deleted: true, details: { nodes: 1, events: 0, metrics: 0, alerts: 0 } };
let context: TaskEscortParityContext;
function coordinator(ctx = context, changed = jest.fn(), deleted = jest.fn()) {
  return renderHook(({ current }) => useRunActions(current, changed, deleted), { initialProps: { current: ctx } });
}
beforeEach(() => {
  jest.resetAllMocks();
  // Test isolation is by scope, not by clearing the production guard between mounts.
  context = { ...actionContext, scopeKey: `${actionContext.scopeKey}:${expect.getState().currentTestName}` };
  Object.assign(runActionsService, createRunActionsService(controller));
  controller.capabilities.mockResolvedValue(capabilities);
  controller.rerun.mockResolvedValue(rerunReceipt);
  controller.analyze.mockResolvedValue(analysisReceipt);
  controller.diagnose.mockResolvedValue(diagnosisReceipt);
  controller.deleteRun.mockResolvedValue(deletion);
});
afterEach(() => jest.restoreAllMocks());

it.each(['unknown', 'accepted'] as const)('retains %s rerun across a real hook unmount and entirely new coordinator, without clearing caches', async outcome => {
  if (outcome === 'unknown') controller.rerun.mockRejectedValueOnce(Object.assign(new Error('lost receipt'), { status: 503 }));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  expect(first.result.current.attempt).toMatchObject({ locked: true, busy: false });
  first.unmount();
  const second = coordinator();
  act(() => second.result.current.open('rerun', run));
  expect(second.result.current.attempt?.locked).toBe(true);
  await act(async () => { await second.result.current.refresh(); await second.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(1);
  expect(controller.rerun).toHaveBeenCalledTimes(1);
  expect(second.result.current.attempt?.message).toContain(outcome === 'accepted' ? '尚未确认新 Run' : '不会自动重发');
});

it('preserves an in-flight latch across unmount and a late unknown completion in the new coordinator', async () => {
  const pending = deferred<unknown>();
  controller.rerun.mockReturnValueOnce(pending.promise);
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  let request!: Promise<void>;
  act(() => { request = first.result.current.dispatch(); });
  await act(async () => { await Promise.resolve(); });
  expect(controller.rerun).toHaveBeenCalledTimes(1);
  first.unmount();
  const second = coordinator();
  act(() => second.result.current.open('rerun', run));
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.rerun).toHaveBeenCalledTimes(1);
  await act(async () => { pending.reject(new TypeError('lost after unmount')); await request; });
  expect(second.result.current.attempt).toMatchObject({ busy: false, locked: true });
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.rerun).toHaveBeenCalledTimes(1);
  expect(notifySuccess).not.toHaveBeenCalled();
});

it('keeps a definite 403 mutation rejection explicitly retryable after remount', async () => {
  controller.rerun.mockRejectedValueOnce(Object.assign(new Error('permission denied'), { status: 403 }));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  expect(first.result.current.attempt?.locked).toBe(false);
  first.unmount();
  const second = coordinator();
  act(() => second.result.current.open('rerun', run));
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(2);
  expect(controller.rerun).toHaveBeenCalledTimes(2);
});

it.each([
  { userId: 'bob' }, { scopeKey: 'different-space' }, { workflowId: 'other-workflow' },
])('isolates session attempts for another viewer/space/workflow %j', async patch => {
  controller.rerun.mockRejectedValueOnce(new TypeError('unknown for alice'));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  first.unmount();
  const next = { ...context, ...patch };
  const nextRun = { ...run, workflowId: next.workflowId };
  controller.capabilities.mockResolvedValue({ ...capabilities, workflowId: next.workflowId });
  const second = coordinator(next);
  act(() => second.result.current.open('rerun', nextRun));
  expect(second.result.current.attempt).toBeUndefined();
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.rerun).toHaveBeenLastCalledWith({ ...scope, userId: next.userId, workflowId: next.workflowId }, undefined);
  expect(controller.rerun).toHaveBeenCalledTimes(2);
});

it('does not block or disclose an attempt for another Run', async () => {
  controller.rerun.mockRejectedValueOnce(new TypeError('unknown'));
  const hook = coordinator();
  act(() => hook.result.current.open('rerun', run));
  await act(async () => { await hook.result.current.dispatch(); });
  const other = { ...run, id: 'another-run' };
  controller.capabilities.mockResolvedValue({ ...capabilities, flowId: other.id });
  controller.rerun.mockResolvedValue({ ...rerunReceipt, flowId: other.id });
  act(() => hook.result.current.open('rerun', other));
  expect(hook.result.current.attempt).toBeUndefined();
  await act(async () => { await hook.result.current.dispatch(); });
  expect(controller.rerun).toHaveBeenCalledTimes(2);
});

it.each(['scope-change', 'unmount', 'A-B-A'] as const)('never first-dispatches a stale deletion after delayed preflight: %s', async transition => {
  const pending = deferred<unknown>(), changed = jest.fn(), deleted = jest.fn();
  controller.capabilities.mockReturnValueOnce(pending.promise);
  const hook = coordinator(context, changed, deleted);
  act(() => hook.result.current.open('delete', run));
  let request!: Promise<void>;
  act(() => { request = hook.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(1);
  expect(controller.deleteRun).not.toHaveBeenCalled();
  if (transition === 'unmount') hook.unmount();
  else {
    hook.rerender({ current: { ...context, userId: 'bob' } });
    if (transition === 'A-B-A') {
      hook.rerender({ current: context });
      act(() => hook.result.current.open('delete', run));
    }
  }
  await act(async () => { pending.resolve(capabilities); await request; });
  expect(controller.deleteRun).not.toHaveBeenCalled();
  expect(changed).not.toHaveBeenCalled();
  expect(deleted).not.toHaveBeenCalled();
  expect(notifySuccess).not.toHaveBeenCalled();
  if (transition === 'A-B-A') await act(async () => { await hook.result.current.dispatch(); });
  expect(controller.deleteRun).toHaveBeenCalledTimes(transition === 'A-B-A' ? 1 : 0);
});

it('dispatches exactly once when the delayed preflight scope is still current', async () => {
  const pending = deferred<unknown>();
  controller.capabilities.mockReturnValueOnce(pending.promise);
  const hook = coordinator();
  act(() => hook.result.current.open('delete', run));
  let request!: Promise<void>;
  act(() => { request = hook.result.current.dispatch(); });
  expect(controller.deleteRun).not.toHaveBeenCalled();
  await act(async () => { pending.resolve(capabilities); await request; });
  expect(controller.deleteRun).toHaveBeenCalledTimes(1);
});

it.each([503, 'network'] as const)('allows only explicit retry after a %s preflight failure with zero writes', async failure => {
  const error = failure === 503 ? Object.assign(new Error('capabilities unavailable'), { status: 503 }) : new TypeError('network unavailable');
  controller.capabilities.mockRejectedValueOnce(error);
  const hook = coordinator();
  act(() => hook.result.current.open('rerun', run));
  await act(async () => { await hook.result.current.dispatch(); });
  expect(controller.rerun).not.toHaveBeenCalled();
  expect(controller.capabilities).toHaveBeenCalledTimes(1);
  expect(hook.result.current.attempt).toMatchObject({ busy: false, locked: false, error: error.message });
  expect(hook.result.current.attempt?.message).toContain('未发送');
  expect(hook.result.current.attempt?.message).not.toContain('可能已执行');
  await act(async () => { await hook.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(2);
  expect(controller.rerun).toHaveBeenCalledTimes(1);
});

it('does not retry after a successful preflight followed by mutation 503', async () => {
  controller.rerun.mockRejectedValueOnce(Object.assign(new Error('submit unavailable'), { status: 503 }));
  const hook = coordinator();
  act(() => hook.result.current.open('rerun', run));
  await act(async () => { await hook.result.current.dispatch(); });
  expect(hook.result.current.attempt).toMatchObject({ busy: false, locked: true });
  expect(hook.result.current.attempt?.message).toContain('可能已执行');
  await act(async () => { await hook.result.current.refresh(); await hook.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(1);
  expect(controller.rerun).toHaveBeenCalledTimes(1);
});

it('keeps a shared memory fallback on storage failure and reports that reload protection is unavailable', async () => {
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError'); });
  jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError'); });
  controller.rerun.mockRejectedValueOnce(new TypeError('unknown'));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  first.unmount();
  const second = coordinator();
  act(() => second.result.current.open('rerun', run));
  expect(second.result.current.attempt?.message).toContain('浏览器会话存储不可用');
  expect(second.result.current.attempt?.message).toContain('刷新后无法恢复');
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.rerun).toHaveBeenCalledTimes(1);
});

it.each(['unknown', 'accepted'] as const)('restores only the %s lock marker after a page-module reload, with no private result payload', async outcome => {
  if (outcome === 'unknown') controller.rerun.mockRejectedValueOnce(new TypeError('private response text'));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  first.unmount();
  const key = `${JSON.stringify([context.scopeKey, context.userId, context.workflowId])}|${JSON.stringify(run.id)}|rerun`;
  const storedKey = `task-escort:run-action:v1:${key}`;
  expect(window.sessionStorage.getItem(storedKey)).toBe(outcome);
  // A fresh module has no in-memory coordinator state, just as after reload. Storage is not cleared.
  jest.isolateModules(() => {
    const fresh = require('@/hooks/taskEscortParity/runActionAttempts').runActionAttempts;
    expect(fresh.get(key)).toMatchObject({ busy: false, locked: true });
    expect(fresh.get(key).error).toBeUndefined();
    expect(fresh.get(key).analysis).toBeUndefined();
    expect(fresh.get(key).diagnosis).toBeUndefined();
    expect(fresh.get(key).message).toContain(outcome === 'unknown' ? '可能已执行' : '实际结果仍需核对');
  });
});

it.each([{ scopeKey: 'other-space' }, { workflowId: 'other-workflow' }, { query: { runId: 'other-run' } }, { ready: false }])(
  'blocks a delayed preflight before any write for scope transition %j', async patch => {
    const pending = deferred<unknown>();
    controller.capabilities.mockReturnValueOnce(pending.promise);
    const hook = coordinator();
    act(() => hook.result.current.open('delete', run));
    let request!: Promise<void>;
    act(() => { request = hook.result.current.dispatch(); });
    hook.rerender({ current: { ...context, ...patch } });
    await act(async () => { pending.resolve(capabilities); await request; });
    expect(controller.deleteRun).not.toHaveBeenCalled();
    expect(notifySuccess).not.toHaveBeenCalled();
  },
);

it('recovers a definite preflight failure after remount without leaving a reload lock marker', async () => {
  controller.capabilities.mockRejectedValueOnce(Object.assign(new Error('lookup unavailable'), { status: 503 }));
  const first = coordinator();
  act(() => first.result.current.open('rerun', run));
  await act(async () => { await first.result.current.dispatch(); });
  const key = `${JSON.stringify([context.scopeKey, context.userId, context.workflowId])}|${JSON.stringify(run.id)}|rerun`;
  expect(window.sessionStorage.getItem(`task-escort:run-action:v1:${key}`)).toBeNull();
  first.unmount();
  const second = coordinator();
  act(() => second.result.current.open('rerun', run));
  expect(second.result.current.attempt?.locked).toBe(false);
  await act(async () => { await second.result.current.dispatch(); });
  expect(controller.capabilities).toHaveBeenCalledTimes(2);
  expect(controller.rerun).toHaveBeenCalledTimes(1);
});

it('persists an uncertain marker at the write boundary, not while only the preflight is pending', async () => {
  const preflight = deferred<unknown>(), mutation = deferred<unknown>();
  controller.capabilities.mockReturnValueOnce(preflight.promise);
  controller.rerun.mockReturnValueOnce(mutation.promise);
  const key = `${JSON.stringify([context.scopeKey, context.userId, context.workflowId])}|${JSON.stringify(run.id)}|rerun`;
  const storedKey = `task-escort:run-action:v1:${key}`;
  const hook = coordinator();
  act(() => hook.result.current.open('rerun', run));
  let request!: Promise<void>;
  act(() => { request = hook.result.current.dispatch(); });
  expect(controller.rerun).not.toHaveBeenCalled();
  expect(window.sessionStorage.getItem(storedKey)).toBeNull();
  await act(async () => { preflight.resolve(capabilities); });
  expect(controller.rerun).toHaveBeenCalledTimes(1);
  expect(window.sessionStorage.getItem(storedKey)).toBe('unknown');
  await act(async () => { mutation.resolve(rerunReceipt); await request; });
  expect(window.sessionStorage.getItem(storedKey)).toBe('accepted');
});
