import {
  GUARDIAN_EXPERIMENT_ARMS,
  GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
  parseGuardianExperimentAssignmentEvidence,
  type GuardianExperimentArm,
  type GuardianExperimentCohort,
  type GuardianExperimentConfidenceInterval,
  type GuardianExperimentMetric,
  type GuardianExperimentPairedComparison,
  type GuardianRsiExperimentBuildInput,
  type GuardianRsiExperimentView,
} from "../contracts/guardian-rsi-experiment.js";
import {
  isGuardianRsiEvidenceIdentifier,
  type GuardianRepairEpisode,
} from "../contracts/guardian-rsi.js";

type ExperimentEvidence = {
  experimentArm?: GuardianExperimentArm;
  experimentId?: string;
  manifestDigest?: string;
  mechanismRevisionId?: string;
  botId?: string;
  /** Whether the raw episode carried any immutable experiment-assignment field. */
  assignmentMetadataPresent: boolean;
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
  evidence: ExperimentEvidence;
};

const Z95 = 1.96;

export function asGuardianExperimentEvidence(episode: GuardianRepairEpisode): ExperimentEvidence {
  const raw = episode.evidence as unknown;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return { assignmentMetadataPresent: false };
  const value = raw as Record<string, unknown>;
  const assignment = parseGuardianExperimentAssignmentEvidence(raw);
  const botIdCandidate = value.botId ?? value.bot_id;
  const botId = isGuardianRsiEvidenceIdentifier(botIdCandidate)
    ? botIdCandidate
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
  return {
    experimentArm: assignment?.experimentArm,
    experimentId: assignment?.experimentId,
    manifestDigest: assignment?.manifestDigest,
    mechanismRevisionId: assignment?.mechanismRevisionId,
    botId,
    assignmentMetadataPresent: assignment?.assignmentMetadataPresent ?? false,
    pairKey,
    artifactRefs: refs("artifactRefs"),
    traceRefs: refs("traceRefs"),
  };
}

function hasCompleteBinding(evidence: ExperimentEvidence): boolean {
  return GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA.assignedPairRequires.every(field => Boolean(evidence[field]));
}

function hasIncompleteBinding(evidence: ExperimentEvidence): boolean {
  return evidence.assignmentMetadataPresent && !hasCompleteBinding(evidence);
}

/** Keep the v1 scoped key available for audit, independently of pairing eligibility. */
export function deriveGuardianRsiPairKey(episode: GuardianRepairEpisode, evidence = asGuardianExperimentEvidence(episode)): string {
  const schema = GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA;
  const pairKey = evidence.pairKey ?? schema.defaultComponents
    .map(field => episode[field] ?? schema.missingComponentValue).join(schema.defaultComponentSeparator);
  // Explicit pair keys are only meaningful inside the workflow and experiment
  // identity that produced them. Keep legacy records in their own bucket so
  // they remain pairable without allowing them to mix with assigned records.
  const assignmentScope = evidence.assignmentMetadataPresent
    ? ["assigned", evidence.experimentId ?? schema.missingComponentValue, evidence.manifestDigest ?? schema.missingComponentValue]
    : ["legacy"];
  return [episode.workflowId, ...assignmentScope, pairKey].map(encodeURIComponent).join(schema.outerSeparator);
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
  type PairBucket = {
    baseline?: GuardianRepairEpisode;
    candidate?: GuardianRepairEpisode;
    revisions: Partial<Record<"baseline" | "candidate", string>>;
    conflicted: boolean;
  };
  const byKey = new Map<string, PairBucket>();
  for (const entry of entries) {
    if (entry.arm !== "baseline" && entry.arm !== "candidate") continue;
    if (hasIncompleteBinding(entry.evidence)) continue;
    let pair = byKey.get(entry.pairKey);
    if (!pair) {
      pair = { revisions: {}, conflicted: false };
      byKey.set(entry.pairKey, pair);
    }
    if (pair.conflicted) continue;
    // A fully bound observation identifies the arm's revision even before it
    // settles. Conflicting identities disqualify this key, not the whole scope.
    const revision = entry.evidence.mechanismRevisionId;
    if (revision !== undefined) {
      const prior = pair.revisions[entry.arm];
      if (prior !== undefined && prior !== revision) {
        pair.conflicted = true;
        continue;
      }
      pair.revisions[entry.arm] = revision;
    }
    if (entry.episode.phase !== "settled"
      || (entry.episode.resolution !== "rescued" && entry.episode.resolution !== "failed")) continue;
    const earliest = pair[entry.arm];
    if (!earliest || entry.episode.createdAt < earliest.createdAt
      || (entry.episode.createdAt === earliest.createdAt && entry.episode.episodeId < earliest.episodeId)) {
      pair[entry.arm] = entry.episode;
    }
  }
  // Materialize trace rows once from eligible, non-conflicting buckets, then use
  // those same rows for every count, the point estimate and the interval.
  const pairs = [...byKey.entries()]
    .flatMap(([pairKey, pair]) => {
      if (pair.conflicted || !pair.baseline || !pair.candidate) return [];
      const baselineOutcome = pair.baseline.resolution === "rescued" ? 1 : 0;
      const candidateOutcome = pair.candidate.resolution === "rescued" ? 1 : 0;
      const difference = candidateOutcome - baselineOutcome;
      const outcome = difference > 0 ? "candidate-win" : difference < 0 ? "baseline-win" : "tie";
      return [{
        pairKey,
        baselineEpisodeId: pair.baseline.episodeId,
        candidateEpisodeId: pair.candidate.episodeId,
        outcome,
      } as const];
    })
    // JS code-unit order keeps the trace deterministic without locale dependence.
    .sort((a, b) => (a.pairKey < b.pairKey ? -1 : a.pairKey > b.pairKey ? 1 : 0));
  let candidateWins = 0;
  let baselineWins = 0;
  let ties = 0;
  const differences = pairs.map(({ outcome }) => {
    const difference = outcome === "candidate-win" ? 1 : outcome === "baseline-win" ? -1 : 0;
    if (difference > 0) candidateWins += 1;
    else if (difference < 0) baselineWins += 1;
    else ties += 1;
    return difference;
  });
  // Pair counts only describe complete, eligible baseline/candidate pairs.
  // Unsettled or non-rescue resolutions are excluded before a key becomes a pair.
  const pairCount = pairs.length;
  const comparablePairCount = pairs.length;
  const effect = comparablePairCount > 0
    ? differences.reduce((sum, difference) => sum + difference, 0) / comparablePairCount
    : null;
  let confidenceInterval: GuardianExperimentConfidenceInterval | null = null;
  // A single paired observation cannot estimate variance. Keep the point
  // effect, but do not expose a misleading degenerate 95% interval.
  if (comparablePairCount >= 2) {
    const variance = differences.reduce((sum, difference) => sum + (difference - effect!) ** 2, 0) / (comparablePairCount - 1);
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
    pairs,
  };
}

export function buildGuardianRsiExperimentView(input: GuardianRsiExperimentBuildInput): GuardianRsiExperimentView {
  const entries = input.episodes.map((episode): EpisodeWithMetadata => {
    const evidence = asGuardianExperimentEvidence(episode);
    return {
      episode,
      arm: evidence.experimentArm ?? null,
      pairKey: deriveGuardianRsiPairKey(episode, evidence),
      artifactRefs: evidence.artifactRefs ?? [],
      traceRefs: evidence.traceRefs ?? [],
      evidence,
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
  const incompleteBindings = entries.some(entry => entry.arm !== null && hasIncompleteBinding(entry.evidence));
  const status = assignedEpisodes === 0 ? "unassigned" : unassignedEpisodes > 0 || incompleteBindings ? "partial" : "ready";
  // Include every episode carrying immutable assignment metadata, even when its arm is
  // missing or invalid. Otherwise a mixed set can look like a complete experiment
  // because only the explicitly assigned subset participates in consistency checks.
  const assignmentEntries = entries.filter(entry => entry.arm !== null || entry.evidence.assignmentMetadataPresent);
  const assignmentEvidence = assignmentEntries.map(entry => entry.evidence);
  const experimentIds = [...new Set(assignmentEvidence.map(item => item.experimentId).filter((item): item is string => !!item))].sort();
  const manifestDigests = [...new Set(assignmentEvidence.map(item => item.manifestDigest).filter((item): item is string => !!item))].sort();
  const mechanismRevisionIds = [...new Set(assignmentEvidence.map(item => item.mechanismRevisionId).filter((item): item is string => !!item))].sort();
  const metadataObserved = assignmentEvidence.some(item => item.assignmentMetadataPresent);
  const completeBinding = entries.length > 0
    && entries.every(entry => entry.arm !== null && hasCompleteBinding(entry.evidence));
  const revisionsByArm = new Map<GuardianExperimentArm, Set<string>>();
  assignmentEntries.filter(entry => entry.arm !== null).forEach(entry => {
    const revisions = revisionsByArm.get(entry.arm!) ?? new Set<string>();
    if (entry.evidence.mechanismRevisionId) revisions.add(entry.evidence.mechanismRevisionId);
    revisionsByArm.set(entry.arm!, revisions);
  });
  const armRevisionConsistency = [...revisionsByArm.values()].every(revisions => revisions.size <= 1);
  const consistent = completeBinding && experimentIds.length === 1 && manifestDigests.length === 1 && armRevisionConsistency;
  const assignment = {
    source: !metadataObserved ? "derived-contract" : consistent ? "episode-evidence" : "inconsistent",
    recorded: consistent,
    experimentId: experimentIds.length === 1 ? experimentIds[0] : null,
    manifestDigest: manifestDigests.length === 1 ? manifestDigests[0] : null,
    mechanismRevisionIds,
    consistent,
  } as const;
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
    assignment,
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
        : incompleteBindings
          ? "实验绑定不完整的记录仅保留作观测，不参与配对比较；未分组记录不计入分组统计。"
          : unassignedEpisodes > 0
            ? "仅部分 episode 携带 experimentArm，未分组数据已从 cohort 和 paired comparison 中排除。"
            : null,
      assignedEpisodes,
      unassignedEpisodes,
    },
  };
}
