import { createRunActionsService } from '@/services/taskEscortParity/runActionsService';
import type { RunActionsController } from '@/services/backendApi/harnessFlow/runActionsController';
import { RunActionContractError } from '@/domain/taskEscortParity/runActions';
jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const scope = { userId: 'alice', workflowId: 'wf', runId: 'run' };
const cap = { flowId: 'run', workflowId: 'wf', canView: true, canAnalyze: true, canAutoHeal: true, canRerun: true, canDelete: true,
  canRetry: false, canAutoHealRun: false, approvalPolicy: 'assigned-only', retryProtocol: null, reasons: {} };
const analysis = { analysisId: 'a', flowId: 'run', workflowId: 'wf', status: 'completed', evidenceStatus: 'complete',
  facts: ['observed'], inferences: ['possible cause'], unknowns: ['not verified'], diagnoses: [], errorCode: null };
const diagnose = { ok: true, diagnosisId: 'd', flowId: 'run', workflowId: 'wf', messageId: 'msg', sessionId: 'session', channel: 'baas', status: 'pending' };
const result = { ok: true, diagnosisId: 'd', workflowId: 'wf', summary: 'Review only', errorChain: [], fixSuggestions: [],
  fixedYaml: 'id: wf\nversion: 3\nnodes: []\n', fixedSpec: { id: 'wf', version: 3, nodes: [], extension: { keep: 'yes' } },
  diff: [{ type: 'change', path: 'config.timeout', oldValue: '10', newValue: '20' }], rawResponse: 'not projected' };
const echoed = { diagnosisId: 'd', flowId: 'run', workflowId: 'wf' };
const rerun = { ok: true, flowId: 'run', requestId: 'req', messageId: 'message-not-run', sessionId: 'session', newFlowId: null };
const deleted = { deleted: true, details: { nodes: 1, events: 2, metrics: 3, alerts: 4 } };
const card = { cardId: 17, flowId: 'run', workflowId: 'wf', nodeId: 'n', workflowTitle: null, message: null, status: 'pending', taskStatus: 'pending',
  personalStatus: null, canAct: false, actionability: 'none', createdAt: 1796500000, approvalUrl: '/approval/17',
  approverIds: ['bob'], approverNames: ['Bob'], notificationIds: null, notificationNames: null, paramsJson: null, inputJson: null, inputSnapshotAt: null };
const page = { role: 'approver', items: [card], nextCursor: null, page: { returned: 1, hasMore: false, nextCursor: null } };
function setup() {
  const api = { capabilities: jest.fn().mockResolvedValue(cap), eligibleBots: jest.fn().mockResolvedValue({ bots: [] }),
    analyze: jest.fn().mockResolvedValue({ ok: true, flowId: 'run', analysisId: 'a', status: 'analyzing' }),
    analysisResult: jest.fn().mockResolvedValue({ analysis }), analysisProgress: jest.fn().mockResolvedValue({ analysisId: 'a', status: 'analyzing', progress: { message: 'Agent is analyzing' } }),
    diagnose: jest.fn().mockResolvedValue(diagnose), diagnosis: jest.fn().mockResolvedValue({ ...echoed, status: 'completed', result }),
    rerun: jest.fn().mockResolvedValue(rerun), deleteRun: jest.fn().mockResolvedValue(deleted), approvals: jest.fn().mockResolvedValue(page) };
  return { api, service: createRunActionsService(api as RunActionsController) };
}

describe('Run actions fail-closed contract service', () => {
  it('maps wire autoheal into diagnosis, not analysis or publication, with exact disabled reason', async () => {
    const { api, service } = setup();
    api.capabilities.mockResolvedValue({ ...cap, canAutoHeal: false, reasons: { autoHeal: 'DIAGNOSIS_UNAVAILABLE' } });
    expect(await service.capabilities(scope)).toMatchObject({ canAnalyze: true, canDiagnose: false, reasons: { diagnose: 'DIAGNOSIS_UNAVAILABLE' } });
    expect(api.diagnose).not.toHaveBeenCalled();
  });
  it.each(['flowId', 'workflowId', 'userId'])('rejects cross-scope capabilities %s', async key => {
    const { api, service } = setup(); api.capabilities.mockResolvedValue({ ...cap, [key]: 'other' });
    await expect(service.analyze(scope)).rejects.toBeInstanceOf(RunActionContractError);
    expect(api.analyze).not.toHaveBeenCalled();
  });
  it.each(['canView', 'canAnalyze', 'canAutoHeal', 'canRerun', 'canDelete', 'reasons'])('rejects missing capability %s before dispatch', async key => {
    const { api, service } = setup(); const raw = { ...cap } as Record<string, unknown>; delete raw[key]; api.capabilities.mockResolvedValue(raw);
    await expect(service.analyze(scope)).rejects.toBeInstanceOf(RunActionContractError);
    expect(api.analyze).not.toHaveBeenCalled();
  });
  it.each([
    ['analyze', 'canAnalyze'], ['diagnose', 'canAutoHeal'], ['rerun', 'canRerun'], ['deleteRun', 'canDelete'],
  ] as const)('preflights %s every time; denied capability dispatches no write', async (action, capability) => {
    const { api, service } = setup(); api.capabilities.mockResolvedValue({ ...cap, [capability]: false });
    await expect(service[action](scope)).rejects.toMatchObject({ status: 403, dispatched: false, unknownOutcome: false });
    expect(api[action]).not.toHaveBeenCalled();
    api.capabilities.mockResolvedValue(cap); await service[action](scope);
    expect(api.capabilities).toHaveBeenCalledTimes(2); expect(api[action]).toHaveBeenCalledTimes(1);
  });
  it.each([false, 'true', undefined, null])('does not grant from malformed/false canView=%j', async canView => {
    const { api, service } = setup(); api.capabilities.mockResolvedValue({ ...cap, canView });
    await expect(service.deleteRun(scope)).rejects.toBeInstanceOf(RunActionContractError);
    expect(api.deleteRun).not.toHaveBeenCalled();
  });
  it('does not turn a canDiagnose-only or contradictory host into a ready autoheal host', async () => {
    const { api, service } = setup(); const raw = { ...cap, canAutoHeal: undefined, canDiagnose: true };
    api.capabilities.mockResolvedValue(raw); await expect(service.diagnose(scope)).rejects.toThrow();
    api.capabilities.mockResolvedValue({ ...cap, canAutoHeal: false, canDiagnose: true }); await expect(service.diagnose(scope)).rejects.toThrow();
    expect(api.diagnose).not.toHaveBeenCalled();
  });
  it('snapshots user/workflow/run before async preflight and rechecks cancellation before the write', async () => {
    const { api, service } = setup();
    let resolve!: (value: unknown) => void; api.capabilities.mockReturnValue(new Promise(done => { resolve = done; }));
    const mutable = { ...scope }, pending = service.analyze(mutable, { botId: 'b' }); mutable.runId = 'other'; resolve(cap);
    await pending;
    expect(api.analyze).toHaveBeenCalledWith(scope, { botId: 'b' }, undefined);
    const controller = new AbortController(); api.capabilities.mockImplementation(async () => { controller.abort(); return cap; });
    api.analyze.mockClear(); await expect(service.analyze(scope, {}, controller.signal)).rejects.toThrow();
    expect(api.analyze).not.toHaveBeenCalled();
  });
  it.each(['analyze', 'diagnose', 'rerun', 'deleteRun'] as const)('preserves %s unknown HTTP failure object and never retries', async action => {
    const { api, service } = setup(); const failure = Object.assign(new Error('unconfirmed'), { status: 503, data: { code: 'UNKNOWN', requestId: 'req' }, toastKey: 'notify', alreadyHandled: true, silent: true });
    api[action].mockRejectedValue(failure);
    await expect(service[action](scope)).rejects.toBe(failure);
    expect(api[action]).toHaveBeenCalledTimes(1); expect(api.capabilities).toHaveBeenCalledTimes(1);
  });
  it('preserves preflight transport metadata and dispatches nothing on failure', async () => {
    const { api, service } = setup(); const failure = Object.assign(new Error('permission unavailable'), { status: 503, apiPath: '/caps', toastKey: 'caps' });
    api.capabilities.mockRejectedValue(failure); await expect(service.diagnose(scope)).rejects.toBe(failure);
    expect(failure).toMatchObject({ status: 503, apiPath: '/caps', toastKey: 'caps', dispatched: false, unknownOutcome: false });
    expect(api.diagnose).not.toHaveBeenCalled();
  });
  it('accepts analysisId receipts and task/step duplicate receipts without pretending duplicates are new tasks', async () => {
    const { api, service } = setup(); expect(await service.analyze(scope, { botId: 'b', botEnv: 'dev', customPrompt: 'ignored' } as never)).toMatchObject({ analysisId: 'a', status: 'analyzing' });
    expect(api.analyze).toHaveBeenCalledWith(scope, { botId: 'b', botEnv: 'dev' }, undefined);
    api.analyze.mockResolvedValue({ ok: true, flowId: 'run', taskId: 't', stepId: 's', status: 'completed', duplicate: true });
    expect(await service.analyze(scope)).toEqual({ ok: true, flowId: 'run', taskId: 't', stepId: 's', status: 'completed', duplicate: true });
  });
  it.each([
    {}, { ok: true }, { ok: true, flowId: 'other', analysisId: 'a', status: 'analyzing' },
    { ok: true, flowId: 'run', taskId: 't', status: 'running' }, { ok: true, flowId: 'run', analysisId: 'a', status: '' },
    { ok: true, flowId: 'run', analysisId: 'a', status: 'failed' }, { ok: true, flowId: 'run', analysisId: 'a', status: 'invented' },
  ])('locks unverified analysis receipt rather than accepting %j', async raw => {
    const { api, service } = setup(); api.analyze.mockResolvedValue(raw);
    await expect(service.analyze(scope)).rejects.toMatchObject({ dispatched: true, unknownOutcome: true, data: raw });
    expect(api.analyze).toHaveBeenCalledTimes(1);
  });
  it('does not invent a Run ID from rerun message ID or accept incomplete delivery', async () => {
    const { api, service } = setup(); expect(await service.rerun(scope)).toEqual(rerun);
    api.rerun.mockResolvedValue({ ...rerun, newFlowId: undefined }); await expect(service.rerun(scope)).rejects.toMatchObject({ unknownOutcome: true });
    api.rerun.mockResolvedValue({ ...rerun, flowId: 'other' }); await expect(service.rerun(scope)).rejects.toMatchObject({ unknownOutcome: true });
    api.rerun.mockResolvedValue({ ...rerun, outcome: 'uncertain' }); await expect(service.rerun(scope)).rejects.toMatchObject({ unknownOutcome: true });
  });
  it('requires verified deleted:true and actual delete counts, not generic 2xx/ok', async () => {
    const { api, service } = setup(); expect(await service.deleteRun(scope)).toEqual(deleted);
    for (const raw of [{ ok: true }, { ...deleted, deleted: false }, { ...deleted, flowId: 'other' }, { deleted: true }]) {
      api.deleteRun.mockResolvedValue(raw); await expect(service.deleteRun(scope)).rejects.toMatchObject({ unknownOutcome: true });
    }
  });
  it('validates bot shape without inferring readiness or inventing bots', async () => {
    const { api, service } = setup(); expect(await service.eligibleBots(scope)).toEqual({ bots: [] });
    api.eligibleBots.mockResolvedValue({ bots: [{ botId: 'b', botName: 'Bot', env: 'pre', secretExtra: 'not projected' }] });
    expect(await service.eligibleBots(scope)).toEqual({ bots: [{ botId: 'b', botName: 'Bot', env: 'pre' }] });
    api.eligibleBots.mockResolvedValue({ bots: [{ botId: 'b', botName: null, env: null }] });
    expect(await service.eligibleBots(scope)).toEqual({ bots: [{ botId: 'b' }] });
    api.eligibleBots.mockResolvedValue({ bots: [{ botId: '' }] }); await expect(service.eligibleBots(scope)).rejects.toThrow();
  });
  it('uses exact workflow/run/analysis IDs for results and permits absent latest analysis', async () => {
    const { api, service } = setup(); expect(await service.analysisResult(scope, 'a')).toEqual({ analysis });
    for (const key of ['analysisId', 'workflowId', 'flowId']) {
      api.analysisResult.mockResolvedValue({ analysis: { ...analysis, [key]: 'other' } });
      await expect(service.analysisResult(scope, 'a')).rejects.toThrow();
    }
    api.analysisResult.mockResolvedValue({ analysis: null }); expect(await service.analysisResult(scope)).toEqual({ analysis: null });
  });
  it('keeps unknown progress nullable and rejects malformed progress, never conflates latest ID with selected receipt', async () => {
    const { api, service } = setup(); expect(await service.analysisProgress(scope)).toMatchObject({ analysisId: 'a', progress: { message: 'Agent is analyzing' } });
    api.analysisProgress.mockResolvedValue({ analysisId: null, status: null, progress: null }); expect(await service.analysisProgress(scope)).toEqual({ analysisId: null, status: null, progress: null });
    for (const raw of [{ analysisId: null, status: 'running', progress: null }, { analysisId: 'a', status: 'running', progress: { message: 42 } }]) {
      api.analysisProgress.mockResolvedValue(raw); await expect(service.analysisProgress(scope)).rejects.toThrow();
    }
  });
  it('retains real enterprise diagnosis candidates and supports receipt-only URL reload via strict server-session echoes', async () => {
    const { api, service } = setup();
    const afterReload = await service.diagnosis(scope, 'd');
    expect(afterReload).toMatchObject({ ...echoed, status: 'completed', result: { fixedYaml: result.fixedYaml, fixedSpec: result.fixedSpec, diff: result.diff } });
    expect(afterReload.result).not.toHaveProperty('rawResponse');
    expect(api.diagnose).not.toHaveBeenCalled();
    expect(await service.diagnose(scope, { customPrompt: 'review only' })).toEqual(diagnose);
    expect(api.diagnose).toHaveBeenCalledWith(scope, { customPrompt: 'review only' }, undefined);
  });
  it.each(['diagnosisId', 'workflowId', 'flowId'])('rejects missing or foreign diagnosis session echo %s after reload', async key => {
    const { api, service } = setup(); const raw = { ...echoed, status: 'pending', [key]: 'other' };
    api.diagnosis.mockResolvedValue(raw); await expect(service.diagnosis(scope, 'd')).rejects.toThrow();
    api.diagnosis.mockResolvedValue({ ...raw, [key]: undefined }); await expect(service.diagnosis(scope, 'd')).rejects.toThrow();
  });
  it('cross-checks observed receipt binding against later caller changes before polling', async () => {
    const { api, service } = setup(); await service.diagnose(scope);
    for (const key of ['userId', 'workflowId', 'runId']) await expect(service.diagnosis({ ...scope, [key]: 'other' }, 'd')).rejects.toThrow();
    expect(api.diagnosis).not.toHaveBeenCalled();
  });
  it('rejects candidate/result ID drift and non-success instead of permitting editor handoff', async () => {
    const { api, service } = setup();
    for (const wrong of [{ ...result, workflowId: 'other' }, { ...result, diagnosisId: 'other' }, { ...result, ok: false }, { ...result, fixedSpec: { id: 'other' } }]) {
      api.diagnosis.mockResolvedValue({ ...echoed, status: 'completed', result: wrong }); await expect(service.diagnosis(scope, 'd')).rejects.toThrow();
    }
  });
  it('reads pending/running/failure without resubmitting; rejects completed status with no result', async () => {
    const { api, service } = setup();
    for (const status of ['pending', 'running', 'failed']) {
      api.diagnosis.mockResolvedValue({ ...echoed, status, ...(status === 'failed' ? { error: 'provider failed' } : {}) });
      expect(await service.diagnosis(scope, 'd')).toMatchObject({ ...echoed, status });
    }
    api.diagnosis.mockResolvedValue({ ...echoed, status: 'completed' }); await expect(service.diagnosis(scope, 'd')).rejects.toThrow();
    expect(api.diagnose).not.toHaveBeenCalled();
  });
  it('rejects malformed or oversized custom prompts without preflighting or dispatching', async () => {
    const { api, service } = setup(); await expect(service.diagnose(scope, { customPrompt: 'x'.repeat(2001) })).rejects.toThrow();
    expect(api.capabilities).not.toHaveBeenCalled(); expect(api.diagnose).not.toHaveBeenCalled();
  });
  it('uses existing workbench card/pagination validator and enforces exact run without inferring canAct', async () => {
    const { api, service } = setup(); expect(await service.approvals(scope)).toMatchObject({ items: [{ cardId: 17, canAct: false }] });
    for (const key of ['workflowId', 'flowId']) {
      api.approvals.mockResolvedValue({ ...page, items: [{ ...card, [key]: 'other' }] }); await expect(service.approvals(scope)).rejects.toThrow();
    }
    api.approvals.mockResolvedValue({ ...page, page: { ...page.page, hasMore: true } }); await expect(service.approvals(scope)).rejects.toThrow();
  });
});

  it('accepts the real llm fallback receipt but never fabricates BaaS delivery IDs', async () => {
    const { api, service } = setup();
    api.diagnose.mockResolvedValue({ ...diagnose, channel: 'llm', messageId: '', sessionId: '' });
    expect(await service.diagnose(scope)).toMatchObject({ channel: 'llm', messageId: '', sessionId: '' });
    api.diagnose.mockResolvedValue({ ...diagnose, messageId: '' });
    await expect(service.diagnose(scope)).rejects.toMatchObject({ unknownOutcome: true });
  });
  it.each([new TypeError('Network failure'), new DOMException('Aborted', 'AbortError')])('preserves network/abort error unchanged: %s', async failure => {
    const { api, service } = setup(); api.rerun.mockRejectedValue(failure);
    await expect(service.rerun(scope)).rejects.toBe(failure); expect(api.rerun).toHaveBeenCalledTimes(1);
  });
  it('rejects nonterminal diagnosis envelopes pretending to be usable status', async () => {
    const { api, service } = setup();
    for (const patch of [{ code: 'ERROR' }, { success: false }, { error: 'upstream error' }, { result }]) {
      api.diagnosis.mockResolvedValue({ ...echoed, status: 'pending', ...patch });
      await expect(service.diagnosis(scope, 'd')).rejects.toThrow();
    }
  });

  it.each(['analyze', 'diagnose', 'rerun', 'deleteRun'] as const)('checks the current-scope guard at the actual %s dispatch boundary', async action => {
    const { api, service } = setup();
    const isCurrent = jest.fn(() => false);
    const pending = action === 'analyze' || action === 'diagnose'
      ? service[action](scope, {}, undefined, isCurrent) : service[action](scope, undefined, isCurrent);
    await expect(pending).rejects.toMatchObject({ dispatched: false, unknownOutcome: false });
    expect(isCurrent).toHaveBeenCalledTimes(1);
    expect(api[action]).not.toHaveBeenCalled();
  });
  it('classifies a frozen preflight failure without losing its HTTP/notification metadata', async () => {
    const { api, service } = setup();
    const failure = Object.freeze(Object.assign(new Error('lookup unavailable'), { status: 503, toastKey: 'caps' }));
    api.capabilities.mockRejectedValue(failure);
    await expect(service.rerun(scope)).rejects.toMatchObject({ message: 'lookup unavailable', status: 503,
      toastKey: 'caps', cause: failure, dispatched: false, unknownOutcome: false });
    expect(api.rerun).not.toHaveBeenCalled();
  });
