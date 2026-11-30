import type { CallbackCompensationContext } from '../../../models/callbackCompensationTypes';

export const callbackCompensationContext: CallbackCompensationContext = {
  scopeKey: 'space-a:alice',
  userId: 'alice',
  workflowId: 'wf/a',
  title: '真实工作流',
};
export const callbackCompensationCapabilities = {
  workflowId: 'wf/a',
  environment: 'PRE',
  canPreview: true as const,
  executionEnabled: true,
  blockedReasons: [],
  configs: [{ configId: 'cfg', name: '通知接收者', receiverId: 'receiver', targetOrigin: 'https://receiver.example' }],
};
export const callbackCompensationPreview = {
  previewId: 'preview',
  workflowId: 'wf/a',
  environment: 'PRE',
  receiver: callbackCompensationCapabilities.configs[0],
  expiresAt: '2099-11-28T10:00:00Z',
  items: [
    {
      itemId: 'eligible',
      flowId: 'run-eligible',
      status: 'eligible' as const,
      reasons: ['NO_TERMINAL_CALLBACK_LOG'],
      payload: { redacted: true },
    },
    { itemId: 'delivered', flowId: 'run-delivered', status: 'delivered' as const, reasons: ['CALLBACK_LOG_EXISTS'], payload: null },
    { itemId: 'review', flowId: 'run-review', status: 'review' as const, reasons: ['FANOUT_REQUIRES_REVIEW'], payload: null },
    {
      itemId: 'ineligible',
      flowId: 'run-ineligible',
      status: 'ineligible' as const,
      reasons: ['NOT_TERMINAL'],
      payload: null,
    },
  ],
  summary: { eligible: 1, delivered: 1, review: 1, ineligible: 1 },
};
export const callbackCompensationBatch = {
  batchId: 'batch/a',
  workflowId: 'wf/a',
  environment: 'PRE',
  status: 'running' as const,
  items: [{ itemId: 'eligible', flowId: 'run-eligible', state: 'queued' as const, auditPending: false }],
  counts: { queued: 1 },
};
export const callbackCompensationDeferred = <T>() => {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
};
