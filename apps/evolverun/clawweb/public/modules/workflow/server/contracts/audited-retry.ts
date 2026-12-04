import type { AuditedRetryDagScopeManifest, AuditedRetryStaticExecutorKind } from './audited-retry-dag-scope.js';

/** Service contract for the audited retry ledger, independent of HTTP and runtime launch. */
export type RetryRequestIdentity = Readonly<{ flowId: string; retryId: string }>;
/** Common v2 identity accepted by registration and producer upload. Legacy routes use their own rules. */
export function isAuditedRetryFlowId(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,189}$/.test(value);
}
export type RegisterAuditedRetry = RetryRequestIdentity & Readonly<{ nodeId: string; reason: string | null }>;
/** flow_retry_requests.attempts is a signed INT in the shared database. */
export const MAX_CLAIM_GENERATION = 2_147_483_647;
export function isExpectedClaimGeneration(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value < MAX_CLAIM_GENERATION;
}
export type ClaimAuditedRetry = RetryRequestIdentity & Readonly<{
  claimToken: string;
  engineId: string;
  leaseMs: number;
  /** 0..MAX_CLAIM_GENERATION-1; 0 for the first lease, otherwise the last observed generation (wire: expected_claim_generation). */
  expectedClaimGeneration: number;
}>;
/** A live receipt, not authorization to replay the business work. Generation is 1..MAX_CLAIM_GENERATION. */
export type ClaimedAuditedRetry = { retryId: string; claimGeneration: number; leaseExpiresAtMs: number };
export type ReadAuditedRetryTargetAttempts = RetryRequestIdentity & Readonly<{ engineId: string }>;
/** Read-only preparation input; zero means no persisted attempt for the exact target. */
export type AuditedRetryTargetAttempts = { retryId: string; maxAttempt: number };
export type AdmitAuditedRetry = RetryRequestIdentity & Readonly<{
  claimToken: string;
  engineId: string;
  previousEpoch: number;
  /** Immutable bytes whose workflowId, recoveryRetryRequestId and recoveryRetryTargetNodeId exactly match the locked run and request. */
  checkpointJson: string;
  /** Immutable version and source revision captured by the engine before preparing the attempt. */
  definitionDigest: string;
  nativeRevision: string;
}>;
/** The exact published release chosen by trusted host configuration. A graph
 * digest alone cannot distinguish the script assets in two different Packs. */
export type AuditedRetryDagAssignment = Readonly<{
  engineId: string;
  workflowId: string;
  definitionDigest: string;
  packId: string;
  workflowVersion: number;
  deployNumber: number;
  tagName: string;
}>;

/** A distinct, server-configured DAG assignment. Never construct it from an engine request. */
export interface AuditedRetryDagProfile {
  forFlow(flowId: string): AuditedRetryDagAssignment | undefined;
  /** Resolve the exact digest from server-owned immutable storage; no latest-version fallback. The
   * result must be the normalized snapshot as pinned at launch, not a request checkpoint. */
  resolvePinnedSnapshot(input: Readonly<{ workflowId: string; definitionDigest: string }>): Promise<unknown>;
}

export type PrepareAuditedRetryDag = RetryRequestIdentity & Readonly<{
  engineId: string;
}>;
export type AuditedRetryDagPreparation = Readonly<{
  retryId: string;
  recoveryRetryScope: AuditedRetryDagScopeManifest;
  /** Maximum persisted attempt for each mutable node only (0 if no exact match). Not a reservation. */
  nodeMaxAttempts: Readonly<Record<string, number>>;
}>;
export type AuditedRetryDagNodeBinding = Readonly<{
  nodeId: string; attempt: number; executionId: string; executorKind: AuditedRetryStaticExecutorKind;
}>;
/** Immutable admission audit projection. It is evidence, not a dispatch token or a stage transition. */
export type AuditedRetryDagAdmissionAuthority = Readonly<{
  definitionDigest: string;
  recoveryRetryScope: AuditedRetryDagScopeManifest;
  initialBindings: readonly AuditedRetryDagNodeBinding[];
}>;

export type RetryAdmission = { status: 'admitted' | 'already_admitted'; retryId: string; retryEpoch: number };
export type RegisteredAuditedRetry = {
  status: 'received' | 'claimed' | 'admitted' | 'rejected' | 'succeeded' | 'failed' | 'cancelled';
  retryId: string;
  retryEpoch: number | null;
  /** Current durable generation, 0 before the first lease. This does not identify the lease owner. */
  claimGeneration: number;
};

export interface AuditedRetryLedger {
  register(input: RegisterAuditedRetry): Promise<RegisteredAuditedRetry>;
  /**
   * A new claim uses a fresh token and CASes the observed generation. A live
   * replay returns the unchanged receipt only for expected+1, same engine,
   * token and original duration. This dormant v2 contract does not change v1.
   */
  claim(input: ClaimAuditedRetry): Promise<ClaimedAuditedRetry>;
  /** Only the current preparation claimant may read its registered target's attempt history. */
  readTargetAttempts(input: ReadAuditedRetryTargetAttempts): Promise<AuditedRetryTargetAttempts>;
  admit(input: AdmitAuditedRetry): Promise<RetryAdmission>;
}

/** Separate service methods: the legacy v2 admission adapter must not invoke these implicitly. */
export interface AuditedRetryDagLedger extends AuditedRetryLedger {
  prepareDag(input: PrepareAuditedRetryDag): Promise<AuditedRetryDagPreparation>;
  admitDag(input: AdmitAuditedRetry): Promise<RetryAdmission>;
}

export class AuditedRetryError extends Error {
  constructor(readonly code: 'invalid_request' | 'run_not_found' | 'retry_not_found' | 'identity_conflict'
    | 'stale_claim' | 'epoch_conflict' | 'checkpoint_conflict' | 'not_retryable'
    | 'stale_execution_owner' | 'execution_conflict'
    | 'producer_not_found' | 'producer_conflict' | 'sequence_gap' | 'event_conflict') {
    super(code);
  }
}
