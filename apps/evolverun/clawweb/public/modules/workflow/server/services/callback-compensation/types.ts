/** Library-style Service API. Only the HTTP adapter owns administrator authentication/CSRF.
 * Actor IDs must come from that trusted adapter, never from a request body.
 */
export class CompensationError extends Error {
  constructor(public readonly code: string, public readonly status: number, message = code) {
    super(message); this.name = 'CompensationError';
  }
}
export interface ReceiverDto { configId: string; name: string; targetOrigin: string }
export interface CapabilitiesDto {
  workflowId: string; environment: string; canPreview: true; executionEnabled: true;
  blockedReasons: string[]; configs: ReceiverDto[];
}
export interface PreviewInput { configId: string; from?: string; to?: string; flowIds?: string[] }
/** `delivered` is a wire-compatible label for an existing terminal-event log, not proof of HTTP receipt. */
export type Eligibility = 'eligible' | 'delivered' | 'review' | 'ineligible';
export type TerminalNotifyEvent = 'workflow_succeeded' | 'workflow_failed' | 'workflow_cancelled';
export interface PreviewItemDto {
  itemId: string; flowId: string; runStatus?: string; notifyEvent?: TerminalNotifyEvent; status: Eligibility; reasons: string[]; payload: unknown | null;
}
export interface PreviewDto {
  previewId: string; workflowId: string; environment: string; receiver: ReceiverDto; expiresAt: string;
  items: PreviewItemDto[]; summary: Record<Eligibility, number>;
}
export interface CreateInput { previewId: string; itemIds: string[]; reason: string; requestKey: string }
export type ItemState = 'queued' | 'sending' | 'received' | 'failed' | 'unknown' | 'skipped';
export interface BatchItemDto {
  itemId: string; flowId: string; runStatus?: string; notifyEvent?: TerminalNotifyEvent; state: ItemState; reason?: string; httpStatus?: number; auditPending: boolean;
}
export interface BatchDto {
  batchId: string; workflowId: string; environment: string;
  status: 'queued' | 'running' | 'stopped' | 'completed'; items: BatchItemDto[]; counts: Record<string, number>;
}
export interface CompensationTransportRequest {
  url: string; rawBody: string; headers: Record<string, string>; timeoutMs: number;
  redirect: 'error'; signal: AbortSignal;
}
/** Exactly one attempt; implementations MUST honor signal/redirect, never retry or follow redirects.
 * Response body and headers are deliberately not collected or persisted.
 */
export type CompensationTransport = (request: CompensationTransportRequest) => Promise<{ status: number }>;
export interface CompensationOptions {
  environment: string; transport: CompensationTransport; now?: () => number;
}
export interface CallbackCompensationServiceApi {
  capabilities(workflowId: string): Promise<CapabilitiesDto>;
  preview(workflowId: string, actorId: string, input: PreviewInput): Promise<PreviewDto>;
  create(workflowId: string, actorId: string, input: CreateInput): Promise<BatchDto>;
  get(workflowId: string, actorId: string, batchId: string): Promise<BatchDto>;
  stop(workflowId: string, actorId: string, batchId: string): Promise<BatchDto>;
  tick(): Promise<void>;
  close(): Promise<void>;
  shutdown(): Promise<void>;
}
