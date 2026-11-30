/** The callback-compensation boundary contains only server-sanitized display data. */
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
  canPreview: true;
  executionEnabled: boolean;
  blockedReasons: string[];
  configs: CallbackCompensationReceiver[];
}
export type CallbackCompensationNotifyEvent = 'workflow_succeeded' | 'workflow_failed' | 'workflow_cancelled';
/** Preview `delivered` means any terminal-event log exists for the workflow/run, regardless of status/config_id/URL; not confirmed HTTP receipt. */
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
  items: CallbackCompensationPreviewItem[];
  summary: Record<CallbackCompensationEligibility, number>;
}
export interface CallbackCompensationRange {
  configId: string;
  from?: string;
  to?: string;
  flowIds?: string[];
}
export interface CallbackCompensationCreate {
  previewId: string;
  itemIds: string[];
  reason: string;
  requestKey: string;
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
export interface CallbackCompensationBatch extends CallbackCompensationScope {
  batchId: string;
  status: 'queued' | 'running' | 'stopped' | 'completed';
  items: CallbackCompensationBatchItem[];
  counts: Record<string, number>;
}

/** Native workspace identity partitions UI state only; server capabilities authorize every operation. */
export interface CallbackCompensationContext {
  workflowId: string;
  userId: string;
  scopeKey: string;
  title?: string;
}
