import type { OverviewRun } from '@/domain/taskEscortParity/overviewTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';

export const actionContext: TaskEscortParityContext = {
  scopeKey: 'alice:workspace', userId: 'alice', workflowId: 'wf', ready: true, workflow: null,
  query: {}, navigate: jest.fn(), refreshWorkflows: jest.fn(),
};
export const actionRun: OverviewRun = {
  id: 'run:one', workflowId: 'wf', workflowTitle: 'Workflow', status: 'failed', nodeCount: 1,
  succeededCount: 0, failedCount: 1, startedAt: 1, completedAt: 2, durationMs: 1,
  totalTokens: null, initiator: 'alice', botId: 'bot', pluginVersion: null, version: 1,
  engine: 'runner', analysisStatus: null,
};
export const actionScope = { userId: 'alice', workflowId: 'wf', runId: actionRun.id };
export const actionCapabilities = {
  flowId: actionRun.id, workflowId: 'wf',
  canView: true, canAnalyze: true, canDiagnose: true, canRerun: true, canDelete: true, reasons: {},
};
export const analysisReceipt = { ok: true as const, flowId: actionRun.id, analysisId: 'analysis', status: 'dispatched' };
export const diagnosisReceipt = { ok: true as const, flowId: actionRun.id, workflowId: 'wf', diagnosisId: 'diagnosis', messageId: 'message', sessionId: 'session', channel: 'baas' as const, status: 'pending' as const };
export const rerunReceipt = { ok: true as const, flowId: actionRun.id, requestId: 'command', messageId: 'message', sessionId: 'session', newFlowId: null };
export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (cause: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
