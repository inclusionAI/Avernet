import {
  isGuardianRsiDigest,
  isGuardianRsiEvidenceIdentifier,
  type GuardianRepairEpisode,
  type GuardianRepairEpisodeStats,
} from "./guardian-rsi.js";

export const GUARDIAN_EXPERIMENT_ARMS = ["baseline", "candidate", "holdout"] as const;
export type GuardianExperimentArm = (typeof GUARDIAN_EXPERIMENT_ARMS)[number];

export type GuardianExperimentAssignmentEvidence = {
  experimentArm: GuardianExperimentArm | undefined;
  experimentId: string | undefined;
  manifestDigest: string | undefined;
  mechanismRevisionId: string | undefined;
  /** Whether raw evidence carries any immutable experiment-assignment field, even if malformed. */
  assignmentMetadataPresent: boolean;
};

const GUARDIAN_EXPERIMENT_IMMUTABLE_ASSIGNMENT_FIELDS = [
  "experimentId",
  "manifestDigest",
  "mechanismRevisionId",
] as const;

/**
 * Parse experiment-assignment evidence shared by the experiment view and its
 * consumers. Returns null only when raw evidence carries none of the arm or
 * assignment fields; malformed values still count as present and parse to
 * undefined. Legacy records that only carry experimentArm remain
 * derived-contract data, so assignmentMetadataPresent tracks only the
 * immutable binding fields.
 */
export function parseGuardianExperimentAssignmentEvidence(
  raw: unknown,
): GuardianExperimentAssignmentEvidence | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  const hasOwn = (key: string): boolean => Object.prototype.hasOwnProperty.call(value, key);
  const assignmentMetadataPresent = GUARDIAN_EXPERIMENT_IMMUTABLE_ASSIGNMENT_FIELDS.some(hasOwn);
  if (!assignmentMetadataPresent && !hasOwn("experimentArm") && !hasOwn("arm")) return null;
  const arm = value.experimentArm ?? value.arm;
  const experimentArm = typeof arm === "string" && GUARDIAN_EXPERIMENT_ARMS.includes(arm as GuardianExperimentArm)
    ? arm as GuardianExperimentArm
    : undefined;
  return {
    experimentArm,
    experimentId: isGuardianRsiEvidenceIdentifier(value.experimentId) ? value.experimentId : undefined,
    manifestDigest: isGuardianRsiDigest(value.manifestDigest) ? value.manifestDigest : undefined,
    mechanismRevisionId: isGuardianRsiEvidenceIdentifier(value.mechanismRevisionId) ? value.mechanismRevisionId : undefined,
    assignmentMetadataPresent,
  };
}

export const GUARDIAN_EXPERIMENT_PAIRING_STRATEGY = "explicit-pair-key-or-default-scoped-v1" as const;
export type GuardianExperimentPairingStrategy = typeof GUARDIAN_EXPERIMENT_PAIRING_STRATEGY;

/**
 * v1 wire recipe (unchanged key bytes): use the normalized explicit key when
 * nonempty, otherwise join the raw default fields first (null runId → "").
 * Append that single string to the scope tuple, encode each outer component
 * with encodeURIComponent, then join. The kind in each scope is a literal.
 * Any own immutable field selects assigned, even if malformed: missing or
 * invalid scope slots serialize as "" for audit, never as a legacy binding.
 * For assigned rows ALL assignedPairRequires fields must validate to count
 * a pair; the mechanism revision belongs to the arm, not the shared key.
 */
export const GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA = {
  id: "guardian-rsi-scoped-pair-key/v1",
  explicitPairKeyField: "episode.evidence.pairKey",
  explicitPairKeyNormalization: "trim-then-first-512-UTF16-code-units",
  defaultComponents: ["flowId", "runId", "nodeId", "failureSignature"],
  defaultComponentSeparator: "\u001f",
  missingComponentValue: "",
  assignedWhenAnyPresent: GUARDIAN_EXPERIMENT_IMMUTABLE_ASSIGNMENT_FIELDS,
  assignedPairRequires: GUARDIAN_EXPERIMENT_IMMUTABLE_ASSIGNMENT_FIELDS,
  scopeComponents: {
    assigned: ["workflowId", "assigned", "experimentId", "manifestDigest"],
    legacy: ["workflowId", "legacy"],
  },
  encoding: "encodeURIComponent-per-outer-component",
  outerSeparator: "|",
} as const;
export type GuardianExperimentPairKeySchema = typeof GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA;

export const GUARDIAN_EXPERIMENT_CSV_ENCODING = "spreadsheet-safe-v1" as const;
export type GuardianExperimentCsvEncoding = typeof GUARDIAN_EXPERIMENT_CSV_ENCODING;

export type GuardianExperimentConfidenceInterval = {
  level: 0.95;
  lower: number;
  upper: number;
  method: "wilson-binomial" | "paired-normal";
};

export type GuardianExperimentMetric = {
  value: number | null;
  numerator: number;
  denominator: number;
  confidenceInterval: GuardianExperimentConfidenceInterval | null;
};

export type GuardianExperimentCohort = {
  arm: GuardianExperimentArm;
  source: "observed" | "unassigned";
  sampleSize: number;
  rescued: number;
  failed: number;
  rescueEligibleSampleSize: number;
  applied: number;
  succeeded: number;
  rescueRate: GuardianExperimentMetric;
  successRate: GuardianExperimentMetric;
  episodeIds: string[];
};

export type GuardianExperimentPairedComparison = {
  /** Compatibility label for the pairing rule; never an episode-scoped pair key. */
  pairKey: "workflow-flow-run-node-failure-signature";
  /** Present in evidence exports; raw experiment views may omit it for compatibility. */
  pairingStrategy?: GuardianExperimentPairingStrategy;
  /** Machine-readable description of the scoped key emitted on each episode. */
  pairKeySchema?: GuardianExperimentPairKeySchema;
  pairCount: number;
  comparablePairCount: number;
  candidateWins: number;
  baselineWins: number;
  ties: number;
  effect: number | null;
  confidenceInterval: GuardianExperimentConfidenceInterval | null;
  /** Counted settlements in scoped pairKey (UTF-16 code-unit) order; only older views omit this array. */
  pairs?: Array<{
    pairKey: string;
    baselineEpisodeId: string;
    candidateEpisodeId: string;
    outcome: "candidate-win" | "baseline-win" | "tie";
  }>;
};

export type GuardianExperimentEpisodeReference = {
  episodeId: string;
  workflowId: string;
  flowId: string;
  runId: string | null;
  detailPath: string;
};

export type GuardianExperimentTraceReference = {
  episodeId: string;
  refs: string[];
};

export type GuardianExperimentReferences = {
  episodeRefs: GuardianExperimentEpisodeReference[];
  traceRefs: GuardianExperimentTraceReference[];
  artifactRefs: string[];
  truncated: boolean;
};

export type GuardianExperimentAssignment = {
  source: "episode-evidence" | "derived-contract" | "inconsistent";
  recorded: boolean;
  experimentId: string | null;
  manifestDigest: string | null;
  mechanismRevisionIds: string[];
  consistent: boolean;
};

export type GuardianExperimentExportFormat = "json" | "csv" | "manifest" | "config";

export type GuardianExperimentConfig = {
  source: GuardianExperimentAssignment["source"];
  recorded: boolean;
  contractVersion: "guardian-rsi-experiment/v1";
  scope: GuardianRsiExperimentView["scope"];
  arms: readonly GuardianExperimentArm[];
  armField: "episode.evidence.experimentArm";
  explicitPairKeyField: "episode.evidence.pairKey";
  /** Compatibility label for the default rule; not an actual episode pair key. */
  defaultPairKey: "workflow-flow-run-node-failure-signature";
  pairingStrategy: GuardianExperimentPairingStrategy;
  pairKeySchema: GuardianExperimentPairKeySchema;
  csvEncoding: GuardianExperimentCsvEncoding;
  outcome: "settled resolution rescued vs failed";
  confidenceLevel: 0.95;
  note: string;
  experimentId: string | null;
  manifestDigest: string | null;
  mechanismRevisionIds: string[];
};

export type GuardianExperimentArtifactManifestEntry = {
  ref: string;
  kind: "artifact-ref";
};

export type GuardianExperimentArtifactManifest = {
  contractVersion: "guardian-rsi-artifact-manifest/v1";
  readOnly: true;
  truncated: boolean;
  artifacts: GuardianExperimentArtifactManifestEntry[];
};

export type GuardianExperimentExportEpisode = {
  episodeId: string;
  workflowId: string;
  flowId: string;
  runId: string | null;
  nodeId: string;
  createdAt: number;
  phase: GuardianRepairEpisode["phase"];
  resolution: GuardianRepairEpisode["resolution"];
  arm: GuardianExperimentArm | null;
  experimentId: string | null;
  manifestDigest: string | null;
  mechanismRevisionId: string | null;
  botId: string | null;
  /** Scoped observation key; equality alone does not make an incomplete binding eligible. */
  pairKey: string;
  /** Redacted failure signature used by the default pairing rule. */
  failureSignature: string;
  applied: boolean;
  succeeded: boolean;
  artifactRefs: string[];
  traceRefs: string[];
  detailPath: string;
};

export type GuardianRsiEvidencePackage = {
  contractVersion: "guardian-rsi-evidence-package/v1";
  readOnly: true;
  deterministic: true;
  generatedAt: number;
  scope: GuardianRsiExperimentView["scope"];
  experiment: GuardianRsiExperimentView;
  experimentConfig: GuardianExperimentConfig;
  artifactManifest: GuardianExperimentArtifactManifest;
  episodes: GuardianExperimentExportEpisode[];
};

export type GuardianRsiExperimentView = {
  contractVersion: "guardian-rsi-experiment/v1";
  readOnly: true;
  deterministic: true;
  scope: {
    workflowId: string | null;
    fromMs: number | null;
    toMs: number | null;
  };
  generatedAt: number;
  overall: {
    sampleSize: number;
    rescued: number;
    failed: number;
    rescueEligibleSampleSize: number;
    rescueRate: GuardianExperimentMetric;
    successRate: GuardianExperimentMetric;
  };
  stats: GuardianRepairEpisodeStats;
  cohorts: Record<GuardianExperimentArm, GuardianExperimentCohort>;
  pairedComparison: GuardianExperimentPairedComparison;
  assignment: GuardianExperimentAssignment;
  references: GuardianExperimentReferences;
  availability: {
    /** Partial also covers arm-labelled observations excluded from pairing due to incomplete bindings. */
    status: "ready" | "partial" | "unassigned";
    reason: string | null;
    assignedEpisodes: number;
    unassignedEpisodes: number;
  };
};

/** Inputs consumed by the deterministic, read-only experiment projection. */
export type GuardianRsiExperimentBuildInput = {
  stats: GuardianRepairEpisodeStats;
  episodes: GuardianRepairEpisode[];
  workflowId: string | null;
  fromMs?: number;
  toMs?: number;
  generatedAt?: number;
  detailPath: (episode: GuardianRepairEpisode) => string;
  truncated?: boolean;
};
