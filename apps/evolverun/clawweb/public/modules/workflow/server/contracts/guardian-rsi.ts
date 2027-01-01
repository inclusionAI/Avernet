export type GuardianRepairEpisodePhase = "proposed" | "settled";
export type GuardianRepairEpisodeResolution = "rescued" | "failed" | "not-applied" | "analysis-degraded";
export type GuardianRepairEpisodeScope = "attempt" | "run" | "workflow";

/** MySQL healing-outcomes.workflow_id/node_id columns are VARCHAR(190). */
export const GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH = 190;

export type GuardianRepairEpisodeEvidence = {
  errorClass?: string;
  rescueAttempt?: boolean;
  failureReason?: string;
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
