/** Network DTOs contain only server-sanitized display data; execution progress is page-local. */
export interface CallbackCompensationScope {
  workflowId: string;
  environment: string;
}
export interface CallbackCompensationReceiver {
  configId: string;
  name: string;
  receiverId?: string;
  targetOrigin: string;
}
export interface CallbackCompensationCapabilities extends CallbackCompensationScope {
  canPreview: boolean;
  executionEnabled: boolean;
  blockedReasons: string[];
  configs: CallbackCompensationReceiver[];
}
export type CallbackCompensationNotifyEvent = 'workflow_succeeded' | 'workflow_failed' | 'workflow_cancelled';
/** Preview `delivered` means a terminal log blocks missing-log compensation, not confirmed HTTP receipt.
 * Explicit run-ID previews may instead mark terminal runs eligible for resend despite existing logs. */
export type CallbackCompensationEligibility = 'eligible' | 'delivered' | 'review' | 'ineligible';
export interface CallbackCompensationPreviewItem {
  itemId: string;
  flowId: string;
  /** Server-provided workflow metadata; older snapshots may omit it. Never infer from delivery state. */
  runStatus?: string;
  notifyEvent?: CallbackCompensationNotifyEvent;
  status: CallbackCompensationEligibility;
  reasons: string[];
  payload: unknown | null;
}
export interface CallbackCompensationPreview extends CallbackCompensationScope {
  previewId: string;
  receiver: CallbackCompensationReceiver;
  expiresAt: string;
  nextCursor?: string;
  items: CallbackCompensationPreviewItem[];
  summary: Record<CallbackCompensationEligibility, number>;
}
export interface CallbackCompensationRange {
  configId: string;
  from?: string;
  to?: string;
  flowIds?: string[];
  limit?: number;
  cursor?: string;
}
export interface CallbackCompensationExecute {
  configId: string;
  flowId: string;
  /** Fresh deterministic fingerprint from a read-only preview, not a durable reservation. */
  itemId: string;
  /** Optional operator context, capped at 500 UTF-16 code units after trimming. */
  reason?: string;
  /** Defaults to false; true must match an explicit run-ID preview fingerprint. */
  resend?: boolean;
}
export type CallbackCompensationItemState = 'queued' | 'sending' | 'received' | 'failed' | 'unknown' | 'skipped';
export interface CallbackCompensationBatchItem {
  itemId: string;
  flowId: string;
  /** Server-provided workflow metadata; older snapshots may omit it. Never infer from delivery state. */
  runStatus?: string;
  notifyEvent?: CallbackCompensationNotifyEvent;
  state: CallbackCompensationItemState;
  reason?: string;
  httpStatus?: number;
  auditPending: boolean;
}
export type CallbackCompensationExecutionResult = Omit<CallbackCompensationBatchItem, 'state'> & {
  state: Exclude<CallbackCompensationItemState, 'queued' | 'sending'>;
};
export type CallbackCompensationExecutionMode = 'page' | 'range';
/** Real, browser-local aggregate metadata; no inferred whole-range total. */
export interface CallbackCompensationExecutionProgress {
  mode: CallbackCompensationExecutionMode;
  phase: 'sending' | 'previewing' | 'completed' | 'stopped';
  batchNumber: number;
  batchTotal: number;
  batchProcessed: number;
  scanned: number;
  discovered: number;
  scanComplete: boolean;
}
/** In-memory browser execution record only. Never fetched, persisted or restored. */
export interface CallbackCompensationBatch extends CallbackCompensationScope {
  batchId: string;
  status: 'queued' | 'running' | 'stopped' | 'completed';
  items: CallbackCompensationBatchItem[];
  counts: Record<string, number>;
  execution?: CallbackCompensationExecutionProgress;
}

/** Native workspace identity partitions UI state only; server capabilities authorize every operation. */
export interface CallbackCompensationContext {
  workflowId: string;
  userId: string;
  scopeKey: string;
  title?: string;
}
