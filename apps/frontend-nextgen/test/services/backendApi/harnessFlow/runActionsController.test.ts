import { runActionsController as api } from '@/services/backendApi/harnessFlow/runActionsController';
import { backendRequest } from '@/services/backendApi/httpClient';
jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = backendRequest as jest.Mock;
const scope = { userId: 'explicit-user', workflowId: 'wf/a ?&', runId: 'r/a ?#&' };
const base = '/openapi/v1/harnessflow/api';
const signal = new AbortController().signal;
beforeEach(() => request.mockReset().mockResolvedValue({}));

describe('Run action same-origin wire protocol', () => {
  it('binds explicit identity, signal and no retries on every endpoint, never forges browser Origin', async () => {
    await api.capabilities(scope, signal);
    await api.eligibleBots(scope, signal);
    await api.analyze(scope, {}, signal);
    await api.analysisResult(scope, undefined, signal);
    await api.analysisProgress(scope, signal);
    await api.diagnose(scope, {}, signal);
    await api.diagnosis(scope, 'diag/a ?&', signal);
    await api.rerun(scope, signal);
    await api.deleteRun(scope, signal);
    await api.approvals(scope, signal);
    expect(request).toHaveBeenCalledTimes(10);
    for (const [url, options] of request.mock.calls) {
      expect(url.startsWith(`${base}/`)).toBe(true);
      expect(options).toMatchObject({ injectUserId: false, retryOnTransient: false, suppressErrorNotification: true, signal,
        headers: { 'X-User-Id': 'explicit-user' } });
      expect(options.headers.Origin).toBeUndefined();
      expect(options.params?.user_id).toBeUndefined();
    }
    expect(request.mock.calls[0][0]).toBe(`${base}/runs/r%2Fa%20%3F%23%26/action-capabilities`);
    expect(request.mock.calls[6][0]).toBe(`${base}/auto-heal/diagnoses/diag%2Fa%20%3F%26`);
  });
  it('uses exact analyze/diagnose bodies and distinct CSRF guards; never sends force or unrelated form fields', async () => {
    await api.analyze(scope, { botId: 'bot/a', botEnv: 'dev', force: true, customPrompt: 'not analysis' } as never, signal);
    expect(request).toHaveBeenLastCalledWith(`${base}/evolve/runs/r%2Fa%20%3F%23%26/analyze`, expect.objectContaining({
      method: 'POST', data: { botId: 'bot/a', botEnv: 'dev' }, headers: { 'X-User-Id': scope.userId, 'Content-Type': 'application/json', 'X-Run-Action-CSRF': '1' },
    }));
    await api.diagnose(scope, { customPrompt: 'review only', flowId: 'other', useBaas: false } as never, signal);
    expect(request.mock.calls.at(-1)?.[1].data).toEqual({ flowId: scope.runId, customPrompt: 'review only' });
    await api.rerun(scope, signal);
    expect(request.mock.calls.at(-1)?.[1]).toMatchObject({ method: 'POST', data: {},
      headers: { 'Content-Type': 'application/json', 'X-Run-Recovery-CSRF': '1' } });
    expect(request.mock.calls.at(-1)?.[1].headers['X-Run-Action-CSRF']).toBeUndefined();
  });
  it('deletes without a body while retaining application/json and the new action CSRF header', async () => {
    await api.deleteRun(scope, signal);
    const [url, options] = request.mock.calls[0];
    expect(url).toBe(`${base}/runs/r%2Fa%20%3F%23%26`);
    expect(options).toMatchObject({ method: 'DELETE', headers: { 'Content-Type': 'application/json', 'X-Run-Action-CSRF': '1' } });
    expect(options).not.toHaveProperty('data');
    expect(options).not.toHaveProperty('rawBody');
  });
  it('encodes selectors with backendRequest params and never double-encodes IDs', async () => {
    await api.eligibleBots(scope, signal);
    expect(request.mock.calls[0][1].params).toEqual({ workflowId: scope.workflowId });
    await api.analysisResult(scope, 'a/?&', signal);
    expect(request.mock.calls[1][1].params).toEqual({ analysisId: 'a/?&' });
    await api.approvals(scope, signal, 'opaque+/=');
    expect(request.mock.calls[2][1].params).toEqual({ workflowId: scope.workflowId, flowId: scope.runId, role: 'approver', limit: 20, cursor: 'opaque+/=' });
    await api.diagnosis(scope, 'diag', signal);
    expect(request.mock.calls[3][1].params).toBeUndefined();
  });
  it('passes transport metadata and aborts through without wrapping or another request', async () => {
    const failure = Object.assign(new Error('unknown'), { status: 502, data: { requestId: 'r' }, toastKey: 'k', silent: true });
    request.mockRejectedValue(failure);
    await expect(api.rerun(scope, signal)).rejects.toBe(failure);
    expect(request).toHaveBeenCalledTimes(1);
    const controller = new AbortController(); controller.abort(); request.mockClear();
    expect(() => api.deleteRun(scope, controller.signal)).toThrow();
    expect(request).not.toHaveBeenCalled();
  });
});
