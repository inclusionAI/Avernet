import {
  GUARDIAN_EXPERIMENT_CSV_ENCODING,
  GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
  GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
  type GuardianExperimentArtifactManifest,
  type GuardianExperimentConfig,
  type GuardianExperimentExportEpisode,
  type GuardianRsiEvidencePackage,
  type GuardianRsiExperimentView,
} from "../contracts/guardian-rsi-experiment.js";
import type { GuardianRepairEpisode } from "../contracts/guardian-rsi.js";
import { asGuardianExperimentEvidence, deriveGuardianRsiPairKey } from "./guardian-rsi-experiment-view.js";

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
  botId: string | null;
  artifactRefs: string[];
  traceRefs: string[];
} {
  const evidence = asGuardianExperimentEvidence(episode);
  return {
    arm: evidence.experimentArm ?? null,
    experimentId: evidence.experimentId ?? null,
    manifestDigest: evidence.manifestDigest ?? null,
    mechanismRevisionId: evidence.mechanismRevisionId ?? null,
    botId: evidence.botId ?? null,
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
    pairingStrategy: GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
    pairKeySchema: GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
    csvEncoding: GUARDIAN_EXPERIMENT_CSV_ENCODING,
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
      botId: evidence.botId,
      pairKey: deriveGuardianRsiPairKey(episode),
      failureSignature: episode.failureSignature,
      applied: episode.applied,
      succeeded: episode.succeeded,
      artifactRefs: evidence.artifactRefs,
      traceRefs: evidence.traceRefs,
      detailPath: reference?.detailPath ?? input.detailPath(episode),
    };
  });
  const experiment: GuardianRsiExperimentView = {
    ...input.view,
    pairedComparison: {
      ...input.view.pairedComparison,
      pairingStrategy: GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
      pairKeySchema: GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA,
    },
  };
  return {
    contractVersion: "guardian-rsi-evidence-package/v1",
    readOnly: true,
    deterministic: true,
    generatedAt: input.view.generatedAt,
    scope: input.view.scope,
    experiment,
    experimentConfig: config(input.view),
    artifactManifest: artifactManifest(input.view),
    episodes,
  };
}

function csvCell(value: unknown): string {
  const text = value == null ? "" : typeof value === "string" ? value : JSON.stringify(value);
  // Quoting alone does not prevent spreadsheet formula evaluation. Preserve
  // numeric cells while neutralizing formula-like user-controlled strings. A
  // leading apostrophe is doubled so this remains reversible for canonical
  // strings that already start with an apostrophe.
  const unsafeFormula = typeof value === "string"
    && /^(?:[\t\r\n]|[\s\p{Cc}\p{Cf}]*[=+@\-＝＋＠－])/u.test(text);
  const safeText = typeof value === "string" && (unsafeFormula || text.startsWith("'"))
    ? `'${text}`
    : text;
  return /[",\n\r]/.test(safeText) ? `"${safeText.replaceAll('"', '""')}"` : safeText;
}

export function renderGuardianRsiEvidenceCsv(pkg: GuardianRsiEvidencePackage): string {
  const header = [
    "rowType", "arm", "experimentId", "manifestDigest", "mechanismRevisionId", "botId", "episodeId", "workflowId", "flowId", "runId", "nodeId", "failureSignature", "episodePairKey", "createdAt", "phase", "resolution",
    "applied", "succeeded", "metricValue", "metricNumerator", "metricDenominator", "ciLower", "ciUpper", "ciMethod",
    "pairKey", "pairCount", "comparablePairCount", "candidateWins", "baselineWins", "ties", "effect", "artifactRefs", "traceRefs", "detailPath",
    "pairingStrategy", "pairKeySchemaId", "csvEncoding",
  ];
  const rows: string[] = [];
  const csvMetadata = [
    GUARDIAN_EXPERIMENT_PAIRING_STRATEGY,
    GUARDIAN_EXPERIMENT_PAIR_KEY_SCHEMA.id,
    GUARDIAN_EXPERIMENT_CSV_ENCODING,
  ].map(csvCell);
  const addMetric = (rowType: string, arm: string, metric: GuardianRsiEvidencePackage["experiment"]["overall"]["rescueRate"]) => rows.push([
    rowType, arm, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null,
    metric.value, metric.numerator, metric.denominator, metric.confidenceInterval?.lower, metric.confidenceInterval?.upper,
    metric.confidenceInterval?.method,
  ].map(csvCell).concat(Array(10).fill(""), csvMetadata).join(","));
  for (const episode of pkg.episodes) rows.push([
    "episode", episode.arm, episode.experimentId, episode.manifestDigest, episode.mechanismRevisionId, episode.botId, episode.episodeId, episode.workflowId, episode.flowId, episode.runId, episode.nodeId, episode.failureSignature, episode.pairKey,
    episode.createdAt, episode.phase, episode.resolution, episode.applied, episode.succeeded,
    null, null, null, null, null, null, null, null, null, null, null, null, null,
    episode.artifactRefs, episode.traceRefs, episode.detailPath,
  ].map(csvCell).concat(csvMetadata).join(","));
  addMetric("overall", "", pkg.experiment.overall.rescueRate);
  for (const arm of ["baseline", "candidate", "holdout"] as const) addMetric(`cohort:${arm}`, arm, pkg.experiment.cohorts[arm].rescueRate);
  const paired = pkg.experiment.pairedComparison;
  rows.push([
    "paired-comparison", null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null,
    null, null, null, paired.confidenceInterval?.lower, paired.confidenceInterval?.upper, paired.confidenceInterval?.method,
    paired.pairKey, paired.pairCount, paired.comparablePairCount, paired.candidateWins, paired.baselineWins, paired.ties, paired.effect,
    null, null, null,
  ].map(csvCell).concat(csvMetadata).join(","));
  return `${header.join(",")}\n${rows.join("\n")}\n`;
}
