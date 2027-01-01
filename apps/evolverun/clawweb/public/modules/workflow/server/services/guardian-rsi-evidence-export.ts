import type {
  GuardianExperimentArtifactManifest,
  GuardianExperimentConfig,
  GuardianExperimentExportEpisode,
  GuardianRsiEvidencePackage,
  GuardianRsiExperimentView,
} from "../contracts/guardian-rsi-experiment.js";
import type { GuardianRepairEpisode } from "../contracts/guardian-rsi.js";
import { asGuardianExperimentEvidence } from "./guardian-rsi-experiment-view.js";

export type GuardianRsiEvidenceExportInput = {
  view: GuardianRsiExperimentView;
  episodes: GuardianRepairEpisode[];
  detailPath: (episode: GuardianRepairEpisode) => string;
};

function readEvidence(episode: GuardianRepairEpisode): {
  arm: GuardianExperimentExportEpisode["arm"];
  experimentId: string | null;
  manifestDigest: string | null;
  mechanismRevisionId: string | null;
  artifactRefs: string[];
  traceRefs: string[];
} {
  const evidence = asGuardianExperimentEvidence(episode);
  return {
    arm: evidence.experimentArm ?? null,
    experimentId: evidence.experimentId ?? null,
    manifestDigest: evidence.manifestDigest ?? null,
    mechanismRevisionId: evidence.mechanismRevisionId ?? null,
    artifactRefs: evidence.artifactRefs ?? [],
    traceRefs: evidence.traceRefs ?? [],
  };
}

function config(view: GuardianRsiExperimentView): GuardianExperimentConfig {
  return {
    source: view.assignment.source,
    recorded: view.assignment.recorded,
    contractVersion: view.contractVersion,
    scope: view.scope,
    arms: ["baseline", "candidate", "holdout"],
    armField: "episode.evidence.experimentArm",
    explicitPairKeyField: "episode.evidence.pairKey",
    defaultPairKey: view.pairedComparison.pairKey,
    outcome: "settled resolution rescued vs failed",
    confidenceLevel: 0.95,
    experimentId: view.assignment.experimentId,
    manifestDigest: view.assignment.manifestDigest,
    mechanismRevisionIds: view.assignment.mechanismRevisionIds,
    note: view.assignment.recorded
      ? "Immutable experiment assignment was reconstructed from consistently matching episode evidence; no promotion or rollback is performed by ClawWeb."
      : view.assignment.source === "inconsistent"
        ? "Episode evidence contains conflicting or incomplete immutable assignment fields; cohort statistics remain read-only and are not treated as a valid experiment manifest."
        : "ClawWeb did not receive a complete immutable experiment assignment; this records only the fields and statistics used by the read-only projection.",
  };
}

function artifactManifest(view: GuardianRsiExperimentView): GuardianExperimentArtifactManifest {
  return {
    contractVersion: "guardian-rsi-artifact-manifest/v1",
    readOnly: true,
    truncated: view.references.truncated,
    artifacts: view.references.artifactRefs.map(ref => ({ ref, kind: "artifact-ref" })),
  };
}

export function buildGuardianRsiEvidencePackage(input: GuardianRsiEvidenceExportInput): GuardianRsiEvidencePackage {
  const episodes = input.episodes.map((episode): GuardianExperimentExportEpisode => {
    const evidence = readEvidence(episode);
    const reference = input.view.references.episodeRefs.find(item => item.episodeId === episode.episodeId);
    return {
      episodeId: episode.episodeId,
      workflowId: episode.workflowId,
      flowId: episode.flowId,
      runId: episode.runId,
      nodeId: episode.nodeId,
      createdAt: episode.createdAt,
      phase: episode.phase,
      resolution: episode.resolution,
      arm: evidence.arm,
      experimentId: evidence.experimentId,
      manifestDigest: evidence.manifestDigest,
      mechanismRevisionId: evidence.mechanismRevisionId,
      applied: episode.applied,
      succeeded: episode.succeeded,
      artifactRefs: evidence.artifactRefs,
      traceRefs: evidence.traceRefs,
      detailPath: reference?.detailPath ?? input.detailPath(episode),
    };
  });
  return {
    contractVersion: "guardian-rsi-evidence-package/v1",
    readOnly: true,
    deterministic: true,
    generatedAt: input.view.generatedAt,
    scope: input.view.scope,
    experiment: input.view,
    experimentConfig: config(input.view),
    artifactManifest: artifactManifest(input.view),
    episodes,
  };
}

function csvCell(value: unknown): string {
  const text = value == null ? "" : typeof value === "string" ? value : JSON.stringify(value);
  return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

export function renderGuardianRsiEvidenceCsv(pkg: GuardianRsiEvidencePackage): string {
  const header = [
    "rowType", "arm", "experimentId", "manifestDigest", "mechanismRevisionId", "episodeId", "workflowId", "flowId", "runId", "nodeId", "createdAt", "phase", "resolution",
    "applied", "succeeded", "metricValue", "metricNumerator", "metricDenominator", "ciLower", "ciUpper", "ciMethod",
    "pairKey", "pairCount", "comparablePairCount", "candidateWins", "baselineWins", "ties", "effect", "artifactRefs", "traceRefs", "detailPath",
  ];
  const rows: string[] = [];
  const addMetric = (rowType: string, arm: string, metric: GuardianRsiEvidencePackage["experiment"]["overall"]["rescueRate"]) => rows.push([
    rowType, arm, null, null, null, null, null, null, null, null, null, null, null, null, null,
    metric.value, metric.numerator, metric.denominator, metric.confidenceInterval?.lower, metric.confidenceInterval?.upper,
    metric.confidenceInterval?.method,
  ].map(csvCell).concat(Array(10).fill("")).join(","));
  for (const episode of pkg.episodes) rows.push([
    "episode", episode.arm, episode.experimentId, episode.manifestDigest, episode.mechanismRevisionId, episode.episodeId, episode.workflowId, episode.flowId, episode.runId, episode.nodeId,
    episode.createdAt, episode.phase, episode.resolution, episode.applied, episode.succeeded,
    null, null, null, null, null, null, null, null, null, null, null, null, null,
    episode.artifactRefs, episode.traceRefs, episode.detailPath,
  ].map(csvCell).join(","));
  addMetric("overall", "", pkg.experiment.overall.rescueRate);
  for (const arm of ["baseline", "candidate", "holdout"] as const) addMetric(`cohort:${arm}`, arm, pkg.experiment.cohorts[arm].rescueRate);
  const paired = pkg.experiment.pairedComparison;
  rows.push([
    "paired-comparison", null, null, null, null, null, null, null, null, null, null, null, null, null, null,
    null, null, null, paired.confidenceInterval?.lower, paired.confidenceInterval?.upper, paired.confidenceInterval?.method,
    paired.pairKey, paired.pairCount, paired.comparablePairCount, paired.candidateWins, paired.baselineWins, paired.ties, paired.effect,
    null, null, null,
  ].map(csvCell).join(","));
  return `${header.join(",")}\n${rows.join("\n")}\n`;
}
