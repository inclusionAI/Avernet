import { describe, expect, it } from "vitest";
import { buildGuardianRsiExperimentView } from "../guardian-rsi-experiment-view.js";
import type { GuardianRepairEpisode, GuardianRepairEpisodeStats } from "../../contracts/guardian-rsi.js";

const stats: GuardianRepairEpisodeStats = {
  total: 4, received: 4, applied: 4, succeeded: 3, failed: 1, rescued: 2, notApplied: 0,
  analysisDegraded: 0, proposed: 0, settled: 4, unverified: 0, appliedRate: 1, successRate: 0.75,
  rescueRate: 2 / 3, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 0,
  failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 0, lessonPrecisionDenominator: 0,
  lessonPrecision: 0, timeToRecoveryMsNumerator: 0, timeToRecoveryMsDenominator: 0, timeToRecoveryMs: 0,
  fallbackNumerator: 0, fallbackDenominator: 4, fallbackRate: 0, costPerRescueMsNumerator: 0,
  costPerRescueMsDenominator: 0, costPerRescueMs: 0, byAction: [], byResolution: [],
};

function episode(id: string, resolution: "rescued" | "failed", createdAt: number, evidence: Record<string, unknown> = {}): GuardianRepairEpisode {
  return {
    episodeId: id, phase: "settled", resolution, flowId: "flow-1", workflowId: "wf-1", runId: "run-1",
    nodeId: "node-1", executorType: "http", attempt: 1, maxAttempts: 1, failureSignature: "timeout:v1",
    observedFailureMode: "timeout", proposedFailureReason: null, action: "retry", lessonIdHit: null,
    analysisStatus: "succeeded", applied: true, succeeded: resolution === "rescued", analysisLatencyMs: 10,
    createdAt, source: "clawmind-guardian", scope: "attempt", evidence: evidence as GuardianRepairEpisode["evidence"],
  };
}

describe("Guardian RSI Experiment View projection", () => {
  it("does not invent arm assignments from ordinary runtime stats", () => {
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [episode("unassigned", "rescued", 10)],
      workflowId: "wf-1",
      generatedAt: 123,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.contractVersion).toBe("guardian-rsi-experiment/v1");
    expect(view.deterministic).toBe(true);
    expect(view.overall.rescueRate.value).toBe(2 / 3);
    expect(view.overall.rescueRate.confidenceInterval).toMatchObject({ level: 0.95, method: "wilson-binomial" });
    expect(view.availability).toMatchObject({ status: "unassigned", assignedEpisodes: 0, unassignedEpisodes: 1 });
    expect(view.cohorts.baseline).toMatchObject({ sampleSize: 0, source: "unassigned" });
    expect(view.cohorts.candidate).toMatchObject({ sampleSize: 0, source: "unassigned" });
    expect(view.cohorts.holdout).toMatchObject({ sampleSize: 0, source: "unassigned" });
    expect(view.pairedComparison).toMatchObject({ pairCount: 0, comparablePairCount: 0, effect: null, confidenceInterval: null });
    expect(view.references.episodeRefs).toEqual([{ episodeId: "unassigned", workflowId: "wf-1", flowId: "flow-1", runId: "run-1", detailPath: "/detail/unassigned" }]);
  });

  it("computes observed cohorts and deterministic paired comparison only from explicit metadata", () => {
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("base", "failed", 10, { experimentArm: "baseline", artifactRefs: ["sha256:artifact-a"], traceRefs: ["trace:base"] }),
        episode("candidate", "rescued", 20, { experimentArm: "candidate", artifactRefs: ["sha256:artifact-a", "sha256:artifact-b"], traceRefs: ["trace:candidate"] }),
        episode("holdout", "rescued", 30, { experimentArm: "holdout" }),
      ],
      workflowId: "wf-1",
      generatedAt: 456,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.availability.status).toBe("ready");
    expect(view.cohorts.baseline).toMatchObject({ sampleSize: 1, failed: 1, rescued: 0, rescueRate: { value: 0, denominator: 1 } });
    expect(view.cohorts.candidate).toMatchObject({ sampleSize: 1, rescued: 1, rescueRate: { value: 1, denominator: 1 } });
    expect(view.cohorts.holdout).toMatchObject({ sampleSize: 1, rescued: 1 });
    expect(view.pairedComparison).toMatchObject({ pairCount: 1, comparablePairCount: 1, candidateWins: 1, baselineWins: 0, ties: 0, effect: 1 });
    expect(view.pairedComparison.confidenceInterval).toMatchObject({ lower: 1, upper: 1, method: "paired-normal" });
    expect(view.references.artifactRefs).toEqual(["sha256:artifact-a", "sha256:artifact-b"]);
    expect(view.references.traceRefs).toEqual([
      { episodeId: "base", refs: ["trace:base"] },
      { episodeId: "candidate", refs: ["trace:candidate"] },
    ]);
  });
});
