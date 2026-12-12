import type { RetryRequestIdentity } from './audited-retry.js';

export type RetryExecutionScope = RetryRequestIdentity & Readonly<{ retryEpoch: number }>;
type ExecutionOwner = RetryExecutionScope & Readonly<{ engineId: string; executionToken: string }>;
export type GrantRetryExecution = ExecutionOwner & Readonly<{ claimToken: string }>;
export type RetryExecutionGrant = RetryExecutionScopeWithoutFlow & { status: 'granted' | 'already_granted' };
type RetryExecutionScopeWithoutFlow = Pick<RetryExecutionScope, 'retryEpoch' | 'retryId'>;

type NodeExecution = ExecutionOwner & Readonly<{ executionId: string }>;
export type RegisterRetryNode = NodeExecution & Readonly<{
  nodeId: string; attempt: number; executorType: string | null; inputJson: string | null;
}>;
export const AUDITED_RETRY_NODE_DISPATCH_TYPE = 'audited-retry.node-dispatch.v2';
export const AUDITED_RETRY_NODE_OUTCOME_UNKNOWN_TYPE = 'audited-retry.node-outcome-unknown.v2';
export type AuthorizeRetryNodeDispatch = NodeExecution & Readonly<{ nodeExecutionId: number; expectedVersion: 1 }>;

export type RetryNodeOutcome = 'succeeded' | 'failed' | 'skipped';
export function isRetryNodeOutcome(value: unknown): value is RetryNodeOutcome {
  return value === 'succeeded' || value === 'failed' || value === 'skipped';
}
export type CompleteRetryNode = NodeExecution & Readonly<{
  nodeExecutionId: number; expectedVersion: number; status: RetryNodeOutcome;
  outputJson: string | null; errorText: string | null; durationMs: number | null;
}>;
type NodeReceipt = RetryExecutionScopeWithoutFlow & { executionId: string; nodeExecutionId: number; version: number };
export type RetryNodeRegistration = NodeReceipt & { status: 'registered' | 'already_registered'; version: 1 };
/** A durable authorization record, not evidence of executor entry. The replay receipt does not authorize re-dispatch. */
export type RetryNodeDispatchAuthorization = NodeReceipt & { status: 'dispatch_authorized' | 'already_authorized'; version: 1 };
export type RetryNodeUnknownOutcome = NodeReceipt & { status: 'outcome_unknown_recorded' | 'already_recorded'; version: 1 };
export type RetryNodeCompletion = NodeReceipt & { status: 'completed' | 'already_completed'; outcome: RetryNodeOutcome };

/** Only the explicitly registered target node is covered. Does not run a node or settle the workflow. */
export interface AuditedRetryNodeExecution {
  grant(input: GrantRetryExecution): Promise<RetryExecutionGrant>;
  registerNode(input: RegisterRetryNode): Promise<RetryNodeRegistration>;
  authorizeDispatch(input: AuthorizeRetryNodeDispatch): Promise<RetryNodeDispatchAuthorization>;
  /** Record unresolved evidence, without settling or authorizing another attempt. */
  recordUnknownOutcome(input: AuthorizeRetryNodeDispatch): Promise<RetryNodeUnknownOutcome>;
  /** Requires matching durable dispatch authorization even when replaying a completed result. */
  completeNode(input: CompleteRetryNode): Promise<RetryNodeCompletion>;
}
