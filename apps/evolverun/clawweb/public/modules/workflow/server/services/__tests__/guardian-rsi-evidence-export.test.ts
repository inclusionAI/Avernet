import { describe, expect, it } from "vitest";
import { buildGuardianRsiEvidencePackage, renderGuardianRsiEvidenceCsv } from "../guardian-rsi-evidence-export.js";
import { buildGuardianRsiExperimentView } from "../guardian-rsi-experiment-view.js";
import type { GuardianRepairEpisode, GuardianRepairEpisodeStats } from "../../contracts/guardian-rsi.js";

function parseCsvLine(line: string): string[] {
  const cells: string[] = []
  let cell = ''
  let quoted = false
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index]
    if (char === '"') {
      if (quoted && line[index + 1] === '"') { cell += '"'; index += 1 }
      else quoted = !quoted
    } else if (char === ',' && !quoted) {
      cells.push(cell); cell = ''
    } else cell += char
  }
  cells.push(cell)
  return cells
}

const stats: GuardianRepairEpisodeStats = {
  total: 2, received: 2, applied: 2, succeeded: 1, failed: 1, rescued: 1, notApplied: 0,
  analysisDegraded: 0, proposed: 0, settled: 2, unverified: 0, appliedRate: 1, successRate: 0.5,
  rescueRate: 0.5, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 0,
  failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 0, lessonPrecisionDenominator: 0,
  lessonPrecision: 0, timeToRecoveryMsNumerator: 0, timeToRecoveryMsDenominator: 0,
  timeToRecoveryMs: 0, fallbackNumerator: 0, fallbackDenominator: 2, fallbackRate: 0,
  costPerRescueMsNumerator: 10, costPerRescueMsDenominator: 1, costPerRescueMs: 10,
  byAction: [], byResolution: [],
};

function episode(
  id: string,
  resolution: "rescued" | "failed",
  arm: "baseline" | "candidate",
  metadata: Record<string, unknown> = {},
): GuardianRepairEpisode {
  return {
    episodeId: id, phase: "settled", resolution, flowId: "flow-1", workflowId: "wf-1", runId: "run-1",
    nodeId: "node-1", executorType: "http", attempt: 1, maxAttempts: 1, failureSignature: "timeout:v1",
    observedFailureMode: "timeout", proposedFailureReason: null, action: "retry", lessonIdHit: null,
    analysisStatus: "succeeded", applied: true, succeeded: resolution === "rescued", analysisLatencyMs: 10,
    createdAt: id === "base" ? 10 : 20, source: "clawmind-guardian", scope: "attempt",
    evidence: {
      experimentArm: arm,
      artifactRefs: ["sha256:artifact-a"],
      traceRefs: [`trace:${id}`],
      ...metadata,
    } as never,
  };
}

describe("Guardian RSI evidence package export", () => {
  it("keeps only allowlisted episode evidence and records absent config instead of inventing it", () => {
    const episodes = [
      episode("base", "failed", "baseline", {
        experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "baseline:r3",
      }),
      episode("candidate", "rescued", "candidate", {
        experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "candidate:r7",
      }),
    ];
    const view = buildGuardianRsiExperimentView({
      stats, episodes, workflowId: "wf-1", generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });
    const pkg = buildGuardianRsiEvidencePackage({ view, episodes, detailPath: item => `/detail/${item.episodeId}` });

    expect(pkg.contractVersion).toBe("guardian-rsi-evidence-package/v1");
    expect(pkg.experimentConfig).toMatchObject({ recorded: true, source: "episode-evidence", confidenceLevel: 0.95, experimentId: "exp-2026-12-31" });
    expect(pkg.artifactManifest.artifacts).toEqual([{ ref: "sha256:artifact-a", kind: "artifact-ref" }]);
    expect(pkg.episodes[0]).toMatchObject({ episodeId: "base", arm: "baseline", traceRefs: ["trace:base"] });
    expect(pkg.episodes[0]).toMatchObject({ experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r3" });
    expect(pkg.episodes[0]).not.toHaveProperty("proposedFailureReason");
    expect(pkg.experiment.pairedComparison).toMatchObject({ comparablePairCount: 1, effect: 1 });
  });

  it("renders a deterministic CSV without prompt or reasoning fields", () => {
    const episodes = [
      episode("base", "failed", "baseline", { experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r3" }),
      episode("candidate", "rescued", "candidate", { experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "candidate:r7" }),
    ];
    const view = buildGuardianRsiExperimentView({
      stats, episodes, workflowId: "wf-1", generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });
    const csv = renderGuardianRsiEvidenceCsv(buildGuardianRsiEvidencePackage({ view, episodes, detailPath: item => `/detail/${item.episodeId}` }));

    expect(csv.split("\n")[0]).toBe("rowType,arm,experimentId,manifestDigest,mechanismRevisionId,episodeId,workflowId,flowId,runId,nodeId,createdAt,phase,resolution,applied,succeeded,metricValue,metricNumerator,metricDenominator,ciLower,ciUpper,ciMethod,pairKey,pairCount,comparablePairCount,candidateWins,baselineWins,ties,effect,artifactRefs,traceRefs,detailPath");
    expect(csv).toContain("episode,baseline,exp-2026-12-31,sha256:");
    expect(csv).toContain("episode,candidate,exp-2026-12-31,sha256:");
    expect(csv).toContain("overall,,,,,,,,,,,,,,,0.5,1,2");
    expect(csv).toContain("cohort:baseline,baseline");
    expect(csv).toContain("cohort:candidate,candidate");
    expect(csv).toContain("cohort:holdout,holdout");
    expect(csv).toContain("workflow-flow-run-node-failure-signature,1,1,1,0,0,1");
    expect(csv).not.toMatch(/prompt|reasoning/i);
    const rows = csv.trim().split("\n").map(parseCsvLine);
    expect(new Set(rows.map(row => row.length))).toEqual(new Set([31]));
    const paired = rows.find(row => row[0] === "paired-comparison");
    expect(paired?.[21]).toBe("workflow-flow-run-node-failure-signature");
    expect(paired?.[28]).toBe("");
    expect(paired?.[29]).toBe("");
    expect(paired?.[30]).toBe("");
    const episodeRow = rows.find(row => row[0] === "episode" && row[1] === "baseline");
    expect(episodeRow?.[2]).toBe("exp-2026-12-31");
    expect(episodeRow?.[3]).toBe(`sha256:${"a".repeat(64)}`);
    expect(episodeRow?.[4]).toBe("baseline:r3");
  });
});
