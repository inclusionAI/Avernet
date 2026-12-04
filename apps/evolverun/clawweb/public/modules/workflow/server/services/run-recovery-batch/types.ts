import type { RunRecoveryDeliveryMode } from '../run-recovery-action.js';

export type RecoveryMode = 'retry' | 'rerun';
export type RecoveryItemStatus = 'ready' | 'skipped' | 'queued' | 'dispatching' | 'awaiting'
  | 'sent' | 'succeeded' | 'failed' | 'unknown' | 'stopped';

export type RecoveryScope = {
  mode: RecoveryMode;
  from: string;
  to: string;
  maxRounds: number;
  intervalSeconds: number;
};

export type RecoveryPreviewScope = RecoveryScope & { executionScope?: 'range' };

export type RecoveryItem = {
  flowId: string;
  completedAt: number;
  nodeId: string | null;
  status: RecoveryItemStatus;
  detail: string | null;
  round: number;
  newFlowId: string | null;
};

export type RecoveryRangeSummary = { scanned: number; sent?: number; succeeded: number; failed: number; skipped: number; unknown: number };
export type RecoveryRangeProgress = { page: number; hasMore: boolean; previous: RecoveryRangeSummary };
type RecoveryRangePreview = { range?: { hasMore: boolean } };

export type RecoveryBatch = RecoveryScope & {
  batchId: string;
  currentRound: number;
  status: 'running' | 'completed' | 'stopped';
  stopRequested: boolean;
  nextRoundAt: number | null;
  items: RecoveryItem[];
  range?: RecoveryRangeProgress;
};

export type RecoveryPreview = { previewId: string; expiresAt: number; items: RecoveryItem[] } & RecoveryRangePreview;
export type RecoveryReadOnlyPreview = { previewOnly: true; items: RecoveryItem[] } & RecoveryRangePreview;

export type RecoveryTarget = {
  flowId: string;
  completedAt: number;
  epoch: number;
};
export type RecoveryAttempt = {
  requestId: string;
  startedAt: number;
  checkedAt: number;
  target: RecoveryTarget;
  botId: string;
  sessionId: string | null;
  messageId: string | null;
};
export type RecoveryAttemptRecord = Pick<RecoveryItem, 'round' | 'status' | 'detail' | 'newFlowId'> & { attempt: RecoveryAttempt | null };
export type RecoveryStoredItem = RecoveryItem & {
  target: RecoveryTarget;
  attempt: RecoveryAttempt | null;
  fingerprint: string | null;
  history?: RecoveryAttemptRecord[];
};
export type RecoveryStoredBatch = Omit<RecoveryBatch, 'items' | 'range'> & {
  workflowId: string;
  items: RecoveryStoredItem[];
  range?: Omit<RecoveryRangeProgress, 'hasMore'> & {
    to: number;
    beforeId: string | null;
  };
};

export class RecoveryBatchError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

export interface RecoveryBatchServiceApi {
  capabilities(): Promise<{ allowed: boolean; previewOnly?: true; singleRoundOnly?: true; entireRange?: true;
    previewOnlyReason?: string; deliveryMode?: RunRecoveryDeliveryMode }>;
  preview(workflowId: string, actorId: string, input: unknown): Promise<RecoveryPreview>;
  previewReadOnly?(workflowId: string, actorId: string, input: unknown): Promise<RecoveryReadOnlyPreview>;
  activate(workflowId: string, actorId: string, previewId: string): Promise<RecoveryBatch>;
  latest(workflowId: string): Promise<RecoveryBatch | null>;
  get(workflowId: string, batchId: string): Promise<RecoveryBatch>;
  stop(workflowId: string, batchId: string): Promise<RecoveryBatch>;
}
