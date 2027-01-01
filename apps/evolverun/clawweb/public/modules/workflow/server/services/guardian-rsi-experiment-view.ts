import {
  GUARDIAN_EXPERIMENT_ARMS,
  type GuardianExperimentArm,
  type GuardianExperimentCohort,
  type GuardianExperimentConfidenceInterval,
  type GuardianExperimentMetric,
  type GuardianExperimentPairedComparison,
  type GuardianRsiExperimentBuildInput,
  type GuardianRsiExperimentView,
} from "../contracts/guardian-rsi-experiment.js";
import type { GuardianRepairEpisode } from "../contracts/guardian-rsi.js";

type ExperimentEvidence = {
  experimentArm?: GuardianExperimentArm;
  pairKey?: string;
  artifactRefs?: string[];
  traceRefs?: string[];
};

type EpisodeWithMetadata = {
  episode: GuardianRepairEpisode;
  arm: GuardianExperimentArm | null;
  pairKey: string;
  artifactRefs: string[];
  traceRefs: string[];
};

const Z95 = 1.96;

export function asGuardianExperimentEvidence(episode: GuardianRepairEpisode): ExperimentEvidence {
  const raw = episode.evidence as unknown;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const value = raw as Record<string, unknown>;
  const arm = value.experimentArm ?? value.arm;
  const experimentArm = typeof arm === "string" && GUARDIAN_EXPERIMENT_ARMS.includes(arm as GuardianExperimentArm)
    ? arm as GuardianExperimentArm
    : undefined;
  const refs = (key: "artifactRefs" | "traceRefs"): string[] => {
    const candidate = value[key];
    if (!Array.isArray(candidate)) return [];
    return [...new Set(candidate.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
      .map(item => item.trim().slice(0, 512)))];
  };
  const pairKey = typeof value.pairKey === "string" && value.pairKey.trim().length > 0
    ? value.pairKey.trim().slice(0, 512)
    : undefined;
  return { experimentArm, pairKey, artifactRefs: refs("artifactRefs"), traceRefs: refs("traceRefs") };
}

function pairingKey(episode: GuardianRepairEpisode, explicit: string | undefined): string {
  return explicit ?? [episode.workflowId, episode.flowId, episode.runId ?? "", episode.nodeId, episode.failureSignature].join("\u001f");
}

function binomialInterval(successes: number, total: number): GuardianExperimentConfidenceInterval | null {
  if (total <= 0) return null;
  const proportion = successes / total;
  const denominator = 1 + (Z95 ** 2 / total);
  const centre = (proportion + (Z95 ** 2 / (2 * total))) / denominator;
  const halfWidth = (Z95 / denominator) * Math.sqrt((proportion * (1 - proportion) / total) + (Z95 ** 2 / (4 * total ** 2)));
  return {
    level: 0.95,
    lower: Math.max(0, centre - halfWidth),
    upper: Math.min(1, centre + halfWidth),
    method: "wilson-binomial",
  };
}

function metric(numerator: number, denominator: number): GuardianExperimentMetric {
  return {
    value: denominator > 0 ? numerator / denominator : null,
    numerator,
    denominator,
    confidenceInterval: binomialInterval(numerator, denominator),
  };
}

function cohort(arm: GuardianExperimentArm, entries: EpisodeWithMetadata[]): GuardianExperimentCohort {
  const sampleSize = entries.length;
  const rescued = entries.filter(({ episode }) => episode.phase === "settled" && episode.resolution === "rescued").length;
  const failed = entries.filter(({ episode }) => episode.phase === "settled" && episode.resolution === "failed").length;
  const applied = entries.filter(({ episode }) => episode.applied).length;
  const succeeded = entries.filter(({ episode }) => episode.succeeded).length;
  return {
    arm,
    source: sampleSize > 0 ? "observed" : "unassigned",
    sampleSize,
    rescued,
    failed,
    rescueEligibleSampleSize: rescued + failed,
    applied,
    succeeded,
    rescueRate: metric(rescued, rescued + failed),
    successRate: metric(succeeded, applied),
    episodeIds: entries.map(({ episode }) => episode.episodeId),
  };
}

function pairedComparison(entries: EpisodeWithMetadata[]): GuardianExperimentPairedComparison {
  const byKey = new Map<string, { baseline?: GuardianRepairEpisode; candidate?: GuardianRepairEpisode }>();
  for (const entry of entries) {
    if (entry.arm !== "baseline" && entry.arm !== "candidate") continue;
    const pair = byKey.get(entry.pairKey) ?? {};
    if (!pair[entry.arm] || entry.episode.createdAt < pair[entry.arm]!.createdAt
      || (entry.episode.createdAt === pair[entry.arm]!.createdAt && entry.episode.episodeId < pair[entry.arm]!.episodeId)) {
      pair[entry.arm] = entry.episode;
    }
    byKey.set(entry.pairKey, pair);
  }
  const pairs = [...byKey.values()].filter(pair => pair.baseline && pair.candidate) as Array<{ baseline: GuardianRepairEpisode; candidate: GuardianRepairEpisode }>;
  let candidateWins = 0;
  let baselineWins = 0;
  let ties = 0;
  const differences = pairs.map(({ baseline, candidate }) => {
    const baselineOutcome = baseline.resolution === "rescued" ? 1 : 0;
    const candidateOutcome = candidate.resolution === "rescued" ? 1 : 0;
    const difference = candidateOutcome - baselineOutcome;
    if (difference > 0) candidateWins += 1;
    else if (difference < 0) baselineWins += 1;
    else ties += 1;
    return difference;
  });
  const pairCount = byKey.size;
  const comparablePairCount = pairs.length;
  const effect = comparablePairCount > 0
    ? differences.reduce((sum, difference) => sum + difference, 0) / comparablePairCount
    : null;
  let confidenceInterval: GuardianExperimentConfidenceInterval | null = null;
  if (comparablePairCount > 0) {
    const variance = comparablePairCount > 1
      ? differences.reduce((sum, difference) => sum + (difference - effect!) ** 2, 0) / (comparablePairCount - 1)
      : 0;
    const halfWidth = Z95 * Math.sqrt(variance / comparablePairCount);
    confidenceInterval = {
      level: 0.95,
      lower: Math.max(-1, effect! - halfWidth),
      upper: Math.min(1, effect! + halfWidth),
      method: "paired-normal",
    };
  }
  return {
    pairKey: "workflow-flow-run-node-failure-signature",
    pairCount,
    comparablePairCount,
    candidateWins,
    baselineWins,
    ties,
    effect,
    confidenceInterval,
  };
}

export function buildGuardianRsiExperimentView(input: GuardianRsiExperimentBuildInput): GuardianRsiExperimentView {
  const entries = input.episodes.map((episode): EpisodeWithMetadata => {
    const evidence = asGuardianExperimentEvidence(episode);
    return {
      episode,
      arm: evidence.experimentArm ?? null,
      pairKey: pairingKey(episode, evidence.pairKey),
      artifactRefs: evidence.artifactRefs ?? [],
      traceRefs: evidence.traceRefs ?? [],
    };
  });
  const byArm = Object.fromEntries(GUARDIAN_EXPERIMENT_ARMS.map(arm => [arm, cohort(arm, entries.filter(entry => entry.arm === arm))])) as Record<GuardianExperimentArm, GuardianExperimentCohort>;
  const rescued = input.stats.rescued;
  const failed = input.stats.failed;
  const overall: GuardianRsiExperimentView["overall"] = {
    sampleSize: input.stats.total,
    rescued,
    failed,
    rescueEligibleSampleSize: rescued + failed,
    rescueRate: metric(rescued, rescued + failed),
    successRate: metric(input.stats.succeeded, input.stats.applied),
  };
  const assignedEpisodes = entries.filter(entry => entry.arm !== null).length;
  const unassignedEpisodes = entries.length - assignedEpisodes;
  const status = assignedEpisodes === 0 ? "unassigned" : unassignedEpisodes > 0 ? "partial" : "ready";
  return {
    contractVersion: "guardian-rsi-experiment/v1",
    readOnly: true,
    deterministic: true,
    scope: {
      workflowId: input.workflowId,
      fromMs: input.fromMs ?? null,
      toMs: input.toMs ?? null,
    },
    generatedAt: input.generatedAt ?? Date.now(),
    overall,
    stats: input.stats,
    cohorts: byArm,
    pairedComparison: pairedComparison(entries),
    references: {
      episodeRefs: input.episodes.map(episode => ({
        episodeId: episode.episodeId,
        workflowId: episode.workflowId,
        flowId: episode.flowId,
        runId: episode.runId,
        detailPath: input.detailPath(episode),
      })),
      traceRefs: entries.filter(entry => entry.traceRefs.length > 0).map(entry => ({ episodeId: entry.episode.episodeId, refs: entry.traceRefs })),
      artifactRefs: [...new Set(entries.flatMap(entry => entry.artifactRefs))].sort(),
      truncated: input.truncated === true,
    },
    availability: {
      status,
      reason: status === "unassigned"
        ? "当前 Guardian RSI episode 未携带 experimentArm；不会把未分组的线上数据伪装成 baseline、candidate 或 holdout。"
        : status === "partial"
          ? "仅部分 episode 携带 experimentArm，未分组数据已从 cohort 和 paired comparison 中排除。"
          : null,
      assignedEpisodes,
      unassignedEpisodes,
    },
  };
}
