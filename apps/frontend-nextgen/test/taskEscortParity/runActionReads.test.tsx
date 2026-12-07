/** @jest-environment jsdom */
import { useRunActionAnalysis } from '@/hooks/taskEscortParity/useRunActionAnalysis';
import { useRunActionDiagnosis } from '@/hooks/taskEscortParity/useRunActionDiagnosis';
import { useRunActionResources } from '@/hooks/taskEscortParity/useRunActionResources';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { act, renderHook, waitFor } from '@testing-library/react';
import { actionContext as context, actionScope as scope, actionCapabilities as capabilities, deferred } from './runActionFixtures';

jest.mock('@/services/taskEscortParity/runActionsService', () => ({ runActionsService: {
  capabilities: jest.fn(), eligibleBots: jest.fn(), approvals: jest.fn(),
  analysisResult: jest.fn(), analysisProgress: jest.fn(), diagnosis: jest.fn(), analyze: jest.fn(), diagnose: jest.fn(),
} }));
const api = jest.mocked(runActionsService);
const analysis = { analysisId: 'analysis', flowId: scope.runId, workflowId: scope.workflowId, evidenceStatus: null, errorCode: null, diagnoses: [], status: 'completed', facts: ['observed'], inferences: [], unknowns: [] };
const completed = { diagnosisId: 'diagnosis', workflowId: scope.workflowId, flowId: scope.runId, status: 'completed' };
beforeEach(() => {
  jest.resetAllMocks();
  api.capabilities.mockResolvedValue(capabilities as never);
  api.eligibleBots.mockResolvedValue({ bots: [{ botId: 'bot' }] } as never);
  api.approvals.mockResolvedValue({ items: [], nextCursor: null } as never);
  api.analysisResult.mockResolvedValue({ analysis } as never);
  api.analysisProgress.mockResolvedValue({ analysisId: 'analysis', status: 'completed', progress: null } as never);
  api.diagnosis.mockResolvedValue(completed as never);
});
afterEach(() => jest.useRealTimers());

it('gates modal reads on capability, kind and readiness; retrying a failed permission read never dispatches', async () => {
  api.capabilities.mockRejectedValueOnce(new Error('permissions unavailable')).mockResolvedValue(capabilities as never);
  const { result, rerender } = renderHook(({ ctx, kind }) => useRunActionResources(ctx, scope.runId, kind), { initialProps: { ctx: context, kind: 'analyze' } });
  await waitFor(() => expect(result.current.capabilities.error).toBe('permissions unavailable'));
  expect(api.eligibleBots).not.toHaveBeenCalled();
  expect(api.approvals).not.toHaveBeenCalled();
  act(() => result.current.capabilities.refresh());
  await waitFor(() => expect(result.current.bots.data).not.toBeNull());
  expect(api.eligibleBots).toHaveBeenCalledWith(scope, expect.any(AbortSignal));
  expect(api.analyze).not.toHaveBeenCalled();
  rerender({ ctx: { ...context, ready: false }, kind: 'approval' });
  expect(result.current.capabilities.data).toBeNull();
  expect(result.current.bots.data).toBeNull();
  expect(api.approvals).not.toHaveBeenCalled();
});

it('denies dependent reads when canView is false even if other capability flags are true', async () => {
  api.capabilities.mockResolvedValue({ ...capabilities, canView: false } as never);
  const { result, rerender } = renderHook(({ kind }) => useRunActionResources(context, scope.runId, kind), { initialProps: { kind: 'analyze' } });
  await waitFor(() => expect(result.current.capabilities.loading).toBe(false));
  expect(api.eligibleBots).not.toHaveBeenCalled();
  rerender({ kind: 'approval' });
  expect(api.approvals).not.toHaveBeenCalled();
});

it.each([{ scopeKey: 'another-space' }, { userId: 'bob' }, { workflowId: 'other' }])('resets pagination and aborts previous modal reads on a scope change %j', async (patch) => {
  const { result, rerender } = renderHook(({ ctx, runId }) => useRunActionResources(ctx, runId, 'approval'), { initialProps: { ctx: context, runId: scope.runId } });
  await waitFor(() => expect(api.approvals).toHaveBeenCalledTimes(1));
  act(() => result.current.setCursor('server-cursor'));
  await waitFor(() => expect(api.approvals).toHaveBeenLastCalledWith(scope, expect.any(AbortSignal), 'server-cursor'));
  const oldSignal = api.approvals.mock.calls.at(-1)![1];
  rerender({ ctx: { ...context, ...patch }, runId: 'other-run' });
  expect(oldSignal?.aborted).toBe(true);
  expect(result.current.cursor).toBeUndefined();
  expect(result.current.approvals.data).toBeNull();
  await waitFor(() => expect(api.approvals).toHaveBeenLastCalledWith({ ...scope, ...('userId' in patch ? { userId: patch.userId } : {}), ...('workflowId' in patch ? { workflowId: patch.workflowId } : {}), runId: 'other-run' }, expect.any(AbortSignal), undefined));
});

it('does not display a late capability response for another run', async () => {
  const old = deferred<typeof capabilities>();
  api.capabilities.mockReturnValueOnce(old.promise as never);
  const { result, rerender } = renderHook(({ runId }) => useRunActionResources(context, runId, 'analyze'), { initialProps: { runId: scope.runId } });
  const signal = api.capabilities.mock.calls[0][1];
  rerender({ runId: 'new-run' });
  expect(signal?.aborted).toBe(true);
  await waitFor(() => expect(result.current.bots.data).not.toBeNull());
  await act(async () => old.resolve({ ...capabilities, canAnalyze: false }));
  expect(result.current.capabilities.data?.canAnalyze).toBe(true);
});

it('polls only reads for the explicitly dispatched analysis and waits through stale analysis IDs', async () => {
  jest.useFakeTimers();
  api.analysisResult.mockResolvedValueOnce({ analysis: { ...analysis, analysisId: 'old' } } as never);
  api.analysisProgress.mockResolvedValueOnce({ analysisId: 'old', status: 'completed', progress: null } as never);
  const { result, unmount } = renderHook(() => useRunActionAnalysis(scope, true, 'analysis', 'dispatched'));
  await act(async () => {});
  expect(result.current.analysis).toBeNull();
  expect(result.current.progress).toBeNull();
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(result.current.analysis?.analysisId).toBe('analysis');
  await act(async () => { jest.advanceTimersByTime(9000); });
  expect(api.analysisResult).toHaveBeenCalledTimes(2);
  expect(api.analysisResult).toHaveBeenLastCalledWith(scope, 'analysis', expect.any(AbortSignal));
  expect(api.analyze).not.toHaveBeenCalled();
  unmount();
  expect(jest.getTimerCount()).toBe(0);
});

it('analysis read failures preserve the dispatched ID and retry reads, never analysis mutations', async () => {
  api.analysisResult.mockRejectedValueOnce(new Error('analysis read failed'));
  const { result } = renderHook(() => useRunActionAnalysis(scope, true, 'analysis', 'dispatched'));
  await waitFor(() => expect(result.current.error).toBe('analysis read failed'));
  act(() => result.current.refresh());
  await waitFor(() => expect(result.current.analysis?.facts).toEqual(['observed']));
  expect(api.analysisResult).toHaveBeenCalledTimes(2);
  expect(api.analyze).not.toHaveBeenCalled();
});

it('clears analysis synchronously on exact scope changes and ignores an old late result', async () => {
  const old = deferred<{ analysis: typeof analysis }>();
  api.analysisResult.mockReturnValueOnce(old.promise as never);
  const { result, rerender } = renderHook(({ runScope, enabled }) => useRunActionAnalysis(runScope, enabled, 'analysis', 'dispatched'), { initialProps: { runScope: scope, enabled: true } });
  const signal = api.analysisResult.mock.calls[0][2];
  rerender({ runScope: { ...scope, runId: 'next-run' }, enabled: false });
  expect(result.current.analysis).toBeNull();
  expect(signal?.aborted).toBe(true);
  await act(async () => old.resolve({ analysis }));
  expect(result.current.analysis).toBeNull();
  expect(result.current.error).toBeNull();
});

it('does not start diagnosis by mounting, polls the real diagnosis ID, then stops at terminal state', async () => {
  jest.useFakeTimers();
  api.diagnosis.mockResolvedValueOnce({ ...completed, status: 'running' } as never);
  const { result, rerender, unmount } = renderHook(({ id }) => useRunActionDiagnosis(scope, id), { initialProps: { id: undefined as string | undefined } });
  expect(api.diagnosis).not.toHaveBeenCalled();
  rerender({ id: 'diagnosis' });
  await act(async () => {});
  expect(result.current.data?.status).toBe('running');
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(result.current.data?.status).toBe('completed');
  await act(async () => { jest.advanceTimersByTime(9000); });
  expect(api.diagnosis).toHaveBeenCalledTimes(2);
  expect(api.diagnosis).toHaveBeenLastCalledWith(scope, 'diagnosis', expect.any(AbortSignal));
  expect(api.diagnose).not.toHaveBeenCalled();
  unmount();
  expect(jest.getTimerCount()).toBe(0);
});

it('diagnosis errors support read-only retry and stale/late results cannot restore old scope data', async () => {
  api.diagnosis.mockRejectedValueOnce(new Error('diagnosis unavailable'));
  const { result, rerender } = renderHook(({ runScope }) => useRunActionDiagnosis(runScope, 'diagnosis'), { initialProps: { runScope: scope } });
  await waitFor(() => expect(result.current.error).toBe('diagnosis unavailable'));
  act(() => result.current.refresh());
  await waitFor(() => expect(result.current.data?.status).toBe('completed'));
  const late = deferred<typeof completed>();
  api.diagnosis.mockReturnValueOnce(late.promise as never);
  act(() => result.current.refresh());
  const signal = api.diagnosis.mock.calls.at(-1)![2];
  rerender({ runScope: { ...scope, workflowId: 'another' } });
  expect(result.current.data).toBeNull();
  expect(signal?.aborted).toBe(true);
  await waitFor(() => expect(result.current.data).not.toBeNull());
  await act(async () => late.reject(new Error('late failure')));
  expect(result.current.error).toBeNull();
  expect(api.diagnose).not.toHaveBeenCalled();
});


it('does not treat an older completed analysis as the new task/step receipt result', async () => {
  jest.useFakeTimers();
  api.analysisResult.mockResolvedValueOnce({ analysis: { ...analysis, analysisId: 'previous-analysis' } });
  api.analysisProgress.mockResolvedValueOnce({ analysisId: 'previous-analysis', status: 'completed', taskId: 'old-task', stepId: 'old-step', progress: null })
    .mockResolvedValue({ analysisId: 'analysis', status: 'completed', taskId: 'task', stepId: 'step', progress: null });
  const { result } = renderHook(() => useRunActionAnalysis(scope, true, undefined, 'completed', 'task', 'step'));
  await act(async () => {});
  expect(result.current.analysis).toBeNull();
  expect(result.current.progress).toBeNull();
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(result.current.analysis?.analysisId).toBe('analysis');
  expect(api.analyze).not.toHaveBeenCalled();
});

it('keeps polling a completed dispatch receipt until its actual result becomes readable', async () => {
  jest.useFakeTimers();
  api.analysisResult.mockResolvedValueOnce({ analysis: null });
  const { result } = renderHook(() => useRunActionAnalysis(scope, true, 'analysis', 'completed'));
  await act(async () => {});
  expect(result.current.analysis).toBeNull();
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(result.current.analysis?.analysisId).toBe('analysis');
  expect(api.analysisResult).toHaveBeenCalledTimes(2);
});

it.each(['created', 'dispatching'])('keeps polling a matching in-flight %s analysis instead of treating it as terminal', async (status) => {
  jest.useFakeTimers();
  api.analysisResult.mockResolvedValueOnce({ analysis: { ...analysis, status } });
  api.analysisProgress.mockResolvedValueOnce({ analysisId: 'analysis', status, progress: null });
  const { result } = renderHook(() => useRunActionAnalysis(scope, true, 'analysis', status));
  await act(async () => {});
  expect(result.current.analysis?.status).toBe(status);
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(result.current.analysis?.status).toBe('completed');
  expect(api.analysisResult).toHaveBeenCalledTimes(2);
  expect(api.analyze).not.toHaveBeenCalled();
});

it.each(['canceled', 'cancelled', 'failed'])('stops polling a confirmed %s analysis progress without waiting forever for an absent result', async (status) => {
  jest.useFakeTimers();
  api.analysisResult.mockResolvedValue({ analysis: null });
  api.analysisProgress.mockResolvedValue({ analysisId: 'analysis', status, progress: null });
  const { result } = renderHook(() => useRunActionAnalysis(scope, true, 'analysis', 'dispatched'));
  await act(async () => {});
  expect(result.current.progress?.status).toBe(status);
  await act(async () => { jest.advanceTimersByTime(9000); });
  expect(api.analysisResult).toHaveBeenCalledTimes(1);
  expect(jest.getTimerCount()).toBe(0);
  expect(api.analyze).not.toHaveBeenCalled();
});
