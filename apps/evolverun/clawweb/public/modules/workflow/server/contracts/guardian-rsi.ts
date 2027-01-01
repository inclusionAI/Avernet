export type GuardianRepairEpisodePhase = "proposed" | "settled";
export type GuardianRepairEpisodeResolution = "rescued" | "failed" | "not-applied" | "analysis-degraded";
export type GuardianRepairEpisodeScope = "attempt" | "run" | "workflow";

/** MySQL healing-outcomes.workflow_id/node_id columns are VARCHAR(190). */
export const GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH = 190;

/** Stable identifiers used to correlate an episode with an experiment and mechanism revision. */
/** Matches ClawMind's bounded experimentId/mechanismRevisionId tokens. */
export const GUARDIAN_RSI_EVIDENCE_IDENTIFIER_MAX_LENGTH = 256;
export const GUARDIAN_RSI_DIGEST_LENGTH = 71;
export const GUARDIAN_RSI_EVIDENCE_IDENTIFIER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/;
export const GUARDIAN_RSI_DIGEST_PATTERN = /^sha256:[0-9a-f]{64}$/;

export function isGuardianRsiEvidenceIdentifier(value: unknown): value is string {
  return typeof value === "string"
    && value.length <= GUARDIAN_RSI_EVIDENCE_IDENTIFIER_MAX_LENGTH
    && GUARDIAN_RSI_EVIDENCE_IDENTIFIER_PATTERN.test(value);
}

export function isGuardianRsiDigest(value: unknown): value is string {
  return typeof value === "string" && GUARDIAN_RSI_DIGEST_PATTERN.test(value);
}

export type GuardianRepairEpisodeExperimentArm = "baseline" | "candidate" | "holdout";

export type GuardianRepairEpisodeEvidence = {
  errorClass?: string;
  rescueAttempt?: boolean;
  failureReason?: string;
  experimentArm?: GuardianRepairEpisodeExperimentArm;
  /** Experiment assignment identifier supplied by the execution manifest. */
  experimentId?: string;
  /** SHA-256 digest of the normalized execution manifest (`sha256:` + 64 lowercase hex chars). */
  manifestDigest?: string;
  /** Mechanism revision identifier used by the Guardian run. */
  mechanismRevisionId?: string;
  pairKey?: string;
  artifactRefs?: string[];
  traceRefs?: string[];
};

/** Redacted, append-only evidence for one ClawMind Guardian decision and outcome. */
export type GuardianRepairEpisode = {
  episodeId: string;
  phase: GuardianRepairEpisodePhase;
  resolution: GuardianRepairEpisodeResolution;
  flowId: string;
  workflowId: string;
  runId: string | null;
  nodeId: string;
  executorType: string;
  attempt: number;
  maxAttempts: number;
  failureSignature: string;
  observedFailureMode: string;
  proposedFailureReason: string | null;
  action: string;
  lessonIdHit: string | null;
  analysisStatus: string | null;
  applied: boolean;
  succeeded: boolean;
  analysisLatencyMs: number | null;
  createdAt: number;
  source: "clawmind-guardian";
  scope: GuardianRepairEpisodeScope;
  evidence: GuardianRepairEpisodeEvidence | null;
};

export type CreateGuardianRepairEpisodeInput = GuardianRepairEpisode;

export type GuardianMechanismStatus = "baseline" | "candidate" | "verified" | "trusted" | "retired";

/** A versioned Guardian policy/operator catalog visible to authorized readers. */
export type GuardianMechanismRevision = {
  mechanismId: string;
  revision: string;
  workflowId: string | null;
  status: GuardianMechanismStatus;
  policyDigest: string;
  operatorCatalogDigest: string | null;
  provenance: Record<string, unknown> | null;
  createdAt: number;
  updatedAt: number;
};

export type GuardianMechanismQuery = {
  workflowId?: string | null;
  includeRetired?: boolean;
};

export type GuardianMechanismUpsertInput = Omit<GuardianMechanismRevision, "createdAt" | "updatedAt"> & {
  createdAt?: number;
  updatedAt?: number;
};

/** Persistence contract shared by the database and deterministic in-memory store. */
export interface GuardianMechanismRegistryStore {
  listMechanisms(options?: GuardianMechanismQuery): Promise<GuardianMechanismRevision[]>;
  upsertMechanism(input: GuardianMechanismUpsertInput): Promise<GuardianMechanismRevision>;
}

export const GUARDIAN_MECHANISM_STATUSES: ReadonlySet<GuardianMechanismStatus> = new Set([
  "baseline", "candidate", "verified", "trusted", "retired",
]);

export type GuardianRepairEpisodeQuery = {
  workflowId?: string | null;
  workflowIds?: string[];
  flowId?: string | null;
  fromMs?: number;
  toMs?: number;
  limit?: number;
  offset?: number;
};

/** Service-side allowlist returned by the detail endpoint. */
export type GuardianRepairEpisodeDetail = Pick<
  GuardianRepairEpisode,
  "episodeId" | "workflowId" | "nodeId" | "resolution" | "analysisLatencyMs" | "failureSignature"
>;

export type GuardianRepairEpisodeStats = {
  total: number;
  received: number;
  applied: number;
  succeeded: number;
  failed: number;
  rescued: number;
  notApplied: number;
  analysisDegraded: number;
  proposed: number;
  settled: number;
  unverified: number;
  appliedRate: number;
  successRate: number;
  /** rescued settled episodes / (rescued settled episodes + failed settled episodes) */
  rescueRate: number;
  /** Rescued settled episodes whose exact workflowId + failureSignature appears again later / rescued settled episodes. */
  failureSignatureRecurrenceNumerator: number;
  failureSignatureRecurrenceDenominator: number;
  failureSignatureRecurrenceRate: number;
  /** Succeeded metric-eligible settled episodes with lessonIdHit / metric-eligible settled episodes with lessonIdHit. */
  lessonPrecisionNumerator: number;
  lessonPrecisionDenominator: number;
  lessonPrecision: number;
  /** Mean milliseconds from a matched proposed episode to a rescued settled episode. */
  timeToRecoveryMsNumerator: number;
  timeToRecoveryMsDenominator: number;
  timeToRecoveryMs: number;
  /** Analysis-degraded episodes / all received episodes. */
  fallbackNumerator: number;
  fallbackDenominator: number;
  fallbackRate: number;
  /** Analysis latency milliseconds per rescued episode; cost proxy until token billing is available. */
  costPerRescueMsNumerator: number;
  costPerRescueMsDenominator: number;
  costPerRescueMs: number;
  byAction: Array<{ action: string; total: number; applied: number; succeeded: number }>;
  byResolution: Array<{ resolution: string; total: number }>;
};
