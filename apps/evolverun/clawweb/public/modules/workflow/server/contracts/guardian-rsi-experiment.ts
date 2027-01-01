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
