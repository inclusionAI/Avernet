import type { GuardianRepairEpisode, GuardianRepairEpisodeStats } from "./guardian-rsi.js";

export const GUARDIAN_EXPERIMENT_ARMS = ["baseline", "candidate", "holdout"] as const;
export type GuardianExperimentArm = (typeof GUARDIAN_EXPERIMENT_ARMS)[number];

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
  pairKey: "workflow-flow-run-node-failure-signature";
  pairCount: number;
  comparablePairCount: number;
  candidateWins: number;
  baselineWins: number;
  ties: number;
  effect: number | null;
  confidenceInterval: GuardianExperimentConfidenceInterval | null;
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
  defaultPairKey: "workflow-flow-run-node-failure-signature";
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
