export type GuardianRepairEpisodePhase = "proposed" | "settled";
export type GuardianRepairEpisodeResolution = "rescued" | "failed" | "not-applied" | "analysis-degraded";
export type GuardianRepairEpisodeScope = "attempt" | "run" | "workflow";

/** MySQL healing-outcomes.workflow_id/node_id columns are VARCHAR(190). */
export const GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH = 190;
export const GUARDIAN_RSI_ERROR_CLASS_MAX_LENGTH = 255;
export const GUARDIAN_RSI_FAILURE_REASON_MAX_LENGTH = 2000;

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
  /** An absent or empty error class means no classification was supplied. */
  errorClass?: string;
  rescueAttempt?: boolean;
  /** Bounded diagnostic text, not an identifier; preserve empty strings, tabs and line breaks. */
  failureReason?: string;
  experimentArm?: GuardianRepairEpisodeExperimentArm;
  /** Experiment assignment identifier supplied by the execution manifest. */
  experimentId?: string;
  /** SHA-256 digest of the normalized execution manifest (`sha256:` + 64 lowercase hex chars). */
  manifestDigest?: string;
  /** Mechanism revision identifier used by the Guardian run. */
  mechanismRevisionId?: string;
  /** Optional bot identity when the engine includes it in the redacted evidence. */
  botId?: string;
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

const GUARDIAN_RSI_PHASES: ReadonlySet<string> = new Set(["proposed", "settled"]);
const GUARDIAN_RSI_RESOLUTIONS: ReadonlySet<string> = new Set(["rescued", "failed", "not-applied", "analysis-degraded"]);
const GUARDIAN_RSI_SCOPES: ReadonlySet<string> = new Set(["attempt", "run", "workflow"]);
const GUARDIAN_RSI_FAILURE_MODES: ReadonlySet<string> = new Set([
  "timeout", "tool-not-found", "output-contract", "param-type-mismatch", "prompt-ambiguity", "other",
]);
const GUARDIAN_RSI_ACTIONS: ReadonlySet<string> = new Set([
  "patch-prompt", "adjust-params", "adjust-timeout", "skip-retry", "retry-as-is", "retry",
  "retry_with_backoff", "switch_preapproved_tool", "skip_optional_node", "replan_remaining_graph",
]);
const GUARDIAN_RSI_ANALYSIS_STATUSES: ReadonlySet<string> = new Set([
  "succeeded", "failed", "timed-out", "cancelled", "invalid-response",
]);
const GUARDIAN_RSI_EVIDENCE_KEYS: ReadonlySet<string> = new Set([
  "errorClass", "rescueAttempt", "failureReason", "experimentArm", "arm", "experimentId", "manifestDigest",
  "mechanismRevisionId", "botId", "pairKey", "artifactRefs", "traceRefs",
]);

function validGuardianRsiText(value: unknown, maxLength: number, required = true): value is string {
  return typeof value === "string"
    && (!required || value.length > 0)
    && value.length <= maxLength
    && !/[\u0000-\u001f\u007f]/u.test(value);
}

// Published key bytes cannot be repaired by replacing invalid code units: doing so
// could merge two distinct pair identities. With /u, this range matches only
// unpaired UTF-16 surrogates (a valid pair is one non-BMP code point).
function validGuardianRsiKeyPart(value: unknown, maxLength: number): value is string {
  return validGuardianRsiText(value, maxLength) && !/[\uD800-\uDFFF]/u.test(value);
}

// Formatting is meaningful in reasons, but is not valid in identifiers or refs.
function validGuardianRsiReason(value: unknown): value is string {
  return typeof value === "string" && value.length <= GUARDIAN_RSI_FAILURE_REASON_MAX_LENGTH
    && !/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/u.test(value);
}

function validGuardianRsiInteger(value: unknown, minimum: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
}

function validGuardianRsiEvidence(value: unknown): value is GuardianRepairEpisodeEvidence | null {
  if (value === null) return true;
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const evidence = value as Record<string, unknown>;
  if (Reflect.ownKeys(evidence).some(key => typeof key !== "string" || !GUARDIAN_RSI_EVIDENCE_KEYS.has(key))) return false;
  if (evidence.errorClass !== undefined && !validGuardianRsiText(evidence.errorClass, GUARDIAN_RSI_ERROR_CLASS_MAX_LENGTH, false)) return false;
  if (evidence.failureReason !== undefined && !validGuardianRsiReason(evidence.failureReason)) return false;
  if (evidence.rescueAttempt !== undefined && typeof evidence.rescueAttempt !== "boolean") return false;
  if (evidence.experimentArm !== undefined && (typeof evidence.experimentArm !== "string"
    || !["baseline", "candidate", "holdout"].includes(evidence.experimentArm))) return false;
  // Assignment fields are retained as opaque, bounded legacy evidence. The
  // experiment parser marks malformed values inconsistent and excludes them
  // from learning gain; rejecting the whole episode would hide useful audit
  // history and break rolling upgrades from the arm alias.
  if (evidence.arm !== undefined && !validGuardianRsiText(evidence.arm, 32)) return false;
  if (evidence.experimentId !== undefined && !validGuardianRsiText(evidence.experimentId, 256)) return false;
  if (evidence.manifestDigest !== undefined && !validGuardianRsiText(evidence.manifestDigest, 128)) return false;
  if (evidence.mechanismRevisionId !== undefined && !validGuardianRsiText(evidence.mechanismRevisionId, 256)) return false;
  if (evidence.botId !== undefined && !isGuardianRsiEvidenceIdentifier(evidence.botId)) return false;
  if (evidence.pairKey !== undefined && !validGuardianRsiKeyPart(evidence.pairKey, 512)) return false;
  for (const key of ["artifactRefs", "traceRefs"] as const) {
    const refs = evidence[key];
    if (refs !== undefined && (!Array.isArray(refs) || refs.length > 16
      || refs.some(ref => !validGuardianRsiText(ref, 512)))) return false;
  }
  return true;
}

/** Shared contract for normalized ingest and decoded storage rows. Never coerces JSON values. */
export function isValidGuardianRepairEpisode(value: unknown): value is GuardianRepairEpisode {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const episode = value as Record<string, unknown>;
  if (!validGuardianRsiKeyPart(episode.episodeId, 64)
    || !/^[^\s\u0000-\u001f]{1,64}$/u.test(episode.episodeId)
    || typeof episode.phase !== "string" || !GUARDIAN_RSI_PHASES.has(episode.phase)
    || typeof episode.resolution !== "string" || !GUARDIAN_RSI_RESOLUTIONS.has(episode.resolution)
    || !validGuardianRsiKeyPart(episode.flowId, 255)
    || !validGuardianRsiKeyPart(episode.workflowId, GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH)
    || (episode.runId !== null && !validGuardianRsiKeyPart(episode.runId, 255))
    || !validGuardianRsiKeyPart(episode.nodeId, GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH)
    || !validGuardianRsiText(episode.executorType, 128)
    || !validGuardianRsiInteger(episode.attempt, 1)
    || !validGuardianRsiInteger(episode.maxAttempts, 1)
    || episode.maxAttempts < episode.attempt
    || !validGuardianRsiKeyPart(episode.failureSignature, 512)
    || typeof episode.observedFailureMode !== "string" || !GUARDIAN_RSI_FAILURE_MODES.has(episode.observedFailureMode)
    || (episode.proposedFailureReason !== null && (!validGuardianRsiReason(episode.proposedFailureReason) || !episode.proposedFailureReason.length))
    || !validGuardianRsiText(episode.action, 128) || !GUARDIAN_RSI_ACTIONS.has(episode.action)
    || (episode.lessonIdHit !== null && !validGuardianRsiText(episode.lessonIdHit, 64))
    || (episode.analysisStatus !== null && (typeof episode.analysisStatus !== "string" || !GUARDIAN_RSI_ANALYSIS_STATUSES.has(episode.analysisStatus)))
    || typeof episode.applied !== "boolean" || typeof episode.succeeded !== "boolean"
    || (episode.succeeded && !episode.applied)
    || (episode.analysisLatencyMs !== null && !validGuardianRsiInteger(episode.analysisLatencyMs, 0))
    || !validGuardianRsiInteger(episode.createdAt, 1)
    || episode.source !== "clawmind-guardian"
    || typeof episode.scope !== "string" || !GUARDIAN_RSI_SCOPES.has(episode.scope)
    || !validGuardianRsiEvidence(episode.evidence)) return false;
  if (episode.phase === "proposed") {
    if (episode.applied || episode.succeeded || (episode.resolution !== "not-applied" && episode.resolution !== "analysis-degraded")) return false;
  } else {
    const settled = episode.resolution === "rescued" ? episode.applied && episode.succeeded
      : episode.resolution === "failed" ? episode.applied && !episode.succeeded
        : !episode.applied && !episode.succeeded;
    if (!settled) return false;
  }
  return true;
}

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

/** Public list projection; excludes persisted evidence and proposed repair details. */
export type GuardianRepairEpisodeListItem = Pick<
  GuardianRepairEpisode,
  | "episodeId"
  | "createdAt"
  | "workflowId"
  | "nodeId"
  | "attempt"
  | "maxAttempts"
  | "failureSignature"
  | "action"
  | "lessonIdHit"
  | "resolution"
  | "phase"
  | "executorType"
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
  /** Linear-interpolated percentile of matched proposal -> rescue deltas; null when no pair exists. */
  timeToRecoveryP50Ms?: number | null;
  timeToRecoveryP95Ms?: number | null;
  /** Candidate settled rescue-rate minus baseline settled rescue-rate; null when either arm has no eligible samples. */
  learningGain?: number | null;
  /** Distinct identifiers observed in the selected episode set; missing identifiers contribute zero. */
  blastRadiusWorkflowCount?: number;
  blastRadiusBotCount?: number;
  blastRadiusRunCount?: number;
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
