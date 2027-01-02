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
      episodes: [episode("unassigned", "rescued", 10, {
        experimentId: "exp-2026-12-31:candidate",
        manifestDigest: `sha256:${"a".repeat(64)}`,
        mechanismRevisionId: "candidate:r7",
      })],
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
    expect(view.pairedComparison).toMatchObject({ pairs: [], pairCount: 0, comparablePairCount: 0, effect: null, confidenceInterval: null });
    expect(view.assignment).toMatchObject({
      source: "inconsistent",
      recorded: false,
      consistent: false,
      experimentId: "exp-2026-12-31:candidate",
      manifestDigest: `sha256:${"a".repeat(64)}`,
      mechanismRevisionIds: ["candidate:r7"],
    });
    expect(view.references.episodeRefs).toEqual([{ episodeId: "unassigned", workflowId: "wf-1", flowId: "flow-1", runId: "run-1", detailPath: "/detail/unassigned" }]);
  });

  it("includes unassigned episodes with any assignment metadata in consistency checks", () => {
    const manifestDigest = `sha256:${"a".repeat(64)}`;
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("base", "failed", 10, {
          experimentArm: "baseline", experimentId: "exp-1", manifestDigest, mechanismRevisionId: "baseline:r1",
        }),
        episode("candidate", "rescued", 11, {
          experimentArm: "candidate", experimentId: "exp-1", manifestDigest, mechanismRevisionId: "candidate:r1",
        }),
        episode("unassigned", "rescued", 12, { experimentId: "exp-1" }),
      ],
      workflowId: "wf-1",
      generatedAt: 456,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.availability).toMatchObject({ status: "partial", assignedEpisodes: 2, unassignedEpisodes: 1 });
    expect(view.assignment).toMatchObject({
      source: "inconsistent",
      recorded: false,
      consistent: false,
      experimentId: "exp-1",
      manifestDigest,
      mechanismRevisionIds: ["baseline:r1", "candidate:r1"],
    });
  });

  it("treats an invalid explicit arm as inconsistent assignment metadata", () => {
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("invalid-arm", "failed", 10, {
          experimentArm: "unknown-arm", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`,
          mechanismRevisionId: "candidate:r1",
        }),
      ],
      workflowId: "wf-1",
      generatedAt: 456,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.availability).toMatchObject({ status: "unassigned", assignedEpisodes: 0, unassignedEpisodes: 1 });
    expect(view.assignment).toMatchObject({
      source: "inconsistent",
      recorded: false,
      consistent: false,
      experimentId: "exp-1",
      mechanismRevisionIds: ["candidate:r1"],
    });
  });

  it("pairs only settled rescued/failed outcomes and leaves one-pair CI empty", () => {
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("baseline-proposed", "failed", 10, { experimentArm: "baseline", pairKey: "pair-1" }),
        episode("candidate-rescued", "rescued", 11, { experimentArm: "candidate", pairKey: "pair-1" }),
        episode("baseline-unsettled", "failed", 12, { experimentArm: "baseline", pairKey: "pair-2" }),
        { ...episode("candidate-not-applied", "failed", 13, { experimentArm: "candidate", pairKey: "pair-2" }), phase: "proposed", resolution: "not-applied", applied: false, succeeded: false },
      ],
      workflowId: "wf-1",
      generatedAt: 456,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.pairedComparison).toMatchObject({ pairCount: 1, comparablePairCount: 1, candidateWins: 1, effect: 1, confidenceInterval: null });
    expect(view.pairedComparison.pairs).toEqual([{
      pairKey: "wf-1|legacy|pair-1", baselineEpisodeId: "baseline-proposed", candidateEpisodeId: "candidate-rescued", outcome: "candidate-win",
    }]);
  });

  it("traces the earliest eligible settlements in scoped-key order and reproduces the counts and point estimate", () => {
    const sample = (key: string, arm: "baseline" | "candidate", id: string, time: number, resolution: "rescued" | "failed") =>
      episode(id, resolution, time, { experimentArm: arm, pairKey: key });
    const episodes: GuardianRepairEpisode[] = [
      sample("a", "baseline", "ba", 10, "rescued"), sample("a", "candidate", "ca", 11, "failed"),
      sample("a", "baseline", "bZ", 10, "failed"), sample("a", "candidate", "cZ", 11, "rescued"),
      sample("a", "baseline", "b0-later", 20, "rescued"),
      { ...sample("a", "candidate", "c0-proposal", 1, "failed"), phase: "proposed", resolution: "not-applied" },
      sample("b", "baseline", "b-b", 2, "rescued"), sample("b", "candidate", "c-b", 3, "failed"),
      sample("Z", "baseline", "b-Z", 2, "failed"), sample("Z", "candidate", "c-Z", 3, "failed"),
      { ...sample("a", "baseline", "b-other", 1, "failed"), workflowId: "wf-2" },
      { ...sample("a", "candidate", "c-other", 1, "rescued"), workflowId: "wf-2" },
    ];
    for (const ordered of [episodes, [...episodes].reverse()]) {
      const { pairedComparison } = buildGuardianRsiExperimentView({
        stats, episodes: ordered, workflowId: null, detailPath: item => `/detail/${item.episodeId}`,
      });
      const rows = pairedComparison.pairs!;
      expect(rows).toEqual([
        { pairKey: "wf-1|legacy|Z", baselineEpisodeId: "b-Z", candidateEpisodeId: "c-Z", outcome: "tie" },
        { pairKey: "wf-1|legacy|a", baselineEpisodeId: "bZ", candidateEpisodeId: "cZ", outcome: "candidate-win" },
        { pairKey: "wf-1|legacy|b", baselineEpisodeId: "b-b", candidateEpisodeId: "c-b", outcome: "baseline-win" },
        { pairKey: "wf-2|legacy|a", baselineEpisodeId: "b-other", candidateEpisodeId: "c-other", outcome: "candidate-win" },
      ]);
      const candidateWins = rows.filter(row => row.outcome === "candidate-win").length;
      const baselineWins = rows.filter(row => row.outcome === "baseline-win").length;
      expect(pairedComparison).toMatchObject({
        pairCount: rows.length, comparablePairCount: rows.length, candidateWins, baselineWins,
        ties: rows.filter(row => row.outcome === "tie").length, effect: (candidateWins - baselineWins) / rows.length,
      });
    }
  });

  const binding = { experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "r1" };

  it.each([
    ["revision only", { mechanismRevisionId: "r1" }],
    ["experiment only", { experimentId: "exp-1" }],
    ["manifest only", { manifestDigest: binding.manifestDigest }],
    ["missing revision", { experimentId: "exp-1", manifestDigest: binding.manifestDigest }],
    ["invalid experiment", { ...binding, experimentId: "invalid id" }],
    ["invalid manifest", { ...binding, manifestDigest: "invalid digest" }],
    ["invalid revision", { ...binding, mechanismRevisionId: "invalid revision" }],
  ] as const)("retains %s evidence without reporting a pair or effect", (_label, metadata) => {
    const view = buildGuardianRsiExperimentView({
      stats, workflowId: "wf-1", detailPath: item => `/detail/${item.episodeId}`,
      episodes: [
        episode("base", "failed", 10, { ...metadata, experimentArm: "baseline", pairKey: "same" }),
        episode("candidate", "rescued", 11, { ...metadata, experimentArm: "candidate", pairKey: "same" }),
      ],
    });
    expect(view.pairedComparison).toMatchObject({ pairs: [], pairCount: 0, comparablePairCount: 0, candidateWins: 0, effect: null, confidenceInterval: null });
    expect(view.availability.status).toBe("partial");
    expect(view.assignment.source).toBe("inconsistent");
    expect(view.cohorts.baseline.episodeIds).toEqual(["base"]);
    expect(view.cohorts.candidate.episodeIds).toEqual(["candidate"]);
  });

  it("keeps arm-only legacy and fully bound pairs independent of incomplete observations", () => {
    const view = buildGuardianRsiExperimentView({
      stats, workflowId: "wf-1", detailPath: item => `/detail/${item.episodeId}`,
      episodes: [
        episode("legacy-b", "rescued", 10, { arm: "baseline" }),
        episode("legacy-c", "failed", 11, { experimentArm: "candidate" }),
        // Same scoped key as the valid baseline; must not win earliest-observation selection.
        episode("incomplete-b", "rescued", 10, { experimentArm: "baseline", experimentId: binding.experimentId, manifestDigest: binding.manifestDigest }),
        episode("assigned-b", "failed", 12, { ...binding, experimentArm: "baseline" }),
        episode("assigned-c", "rescued", 13, { ...binding, experimentArm: "candidate", mechanismRevisionId: "r2" }),
      ],
    });
    expect(view.pairedComparison).toMatchObject({ pairCount: 2, baselineWins: 1, candidateWins: 1, ties: 0, effect: 0 });
    const defaultKey = "flow-1%1Frun-1%1Fnode-1%1Ftimeout%3Av1";
    expect(view.pairedComparison.pairs).toEqual([
      { pairKey: `wf-1|assigned|exp-1|${encodeURIComponent(binding.manifestDigest)}|${defaultKey}`, baselineEpisodeId: "assigned-b", candidateEpisodeId: "assigned-c", outcome: "candidate-win" },
      { pairKey: `wf-1|legacy|${defaultKey}`, baselineEpisodeId: "legacy-b", candidateEpisodeId: "legacy-c", outcome: "baseline-win" },
    ]);
  });

  it("does not pair same-named explicit keys across workflow or experiment identity", () => {
    const digestA = `sha256:${"a".repeat(64)}`;
    const digestB = `sha256:${"b".repeat(64)}`;
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("baseline-exp-1", "failed", 10, {
          ...binding, experimentArm: "baseline", pairKey: "same-pair", experimentId: "exp-1", manifestDigest: digestA,
        }),
        episode("candidate-exp-2", "rescued", 11, {
          ...binding, experimentArm: "candidate", pairKey: "same-pair", experimentId: "exp-2", manifestDigest: digestA,
        }),
        episode("baseline-digest-a", "failed", 12, {
          ...binding, experimentArm: "baseline", pairKey: "same-pair-digest", experimentId: "exp-1", manifestDigest: digestA,
        }),
        episode("candidate-digest-b", "rescued", 13, {
          ...binding, experimentArm: "candidate", pairKey: "same-pair-digest", experimentId: "exp-1", manifestDigest: digestB,
        }),
        { ...episode("candidate-other-workflow", "rescued", 14, {
          ...binding, experimentArm: "candidate", pairKey: "same-pair-workflow", experimentId: "exp-1", manifestDigest: digestA,
        }), workflowId: "wf-2" },
        episode("baseline-workflow", "failed", 15, {
          ...binding, experimentArm: "baseline", pairKey: "same-pair-workflow", experimentId: "exp-1", manifestDigest: digestA,
        }),
      ],
      workflowId: "wf-1",
      generatedAt: 456,
      detailPath: item => `/detail/${item.episodeId}`,
    });

    expect(view.pairedComparison).toMatchObject({
      pairs: [],
      pairCount: 0,
      comparablePairCount: 0,
      candidateWins: 0,
      baselineWins: 0,
      ties: 0,
      effect: null,
    });
  });

  it.each(["baseline", "candidate"] as const)("excludes the entire pair when its %s arm has conflicting revisions", arm => {
    const metadata = { ...binding, pairKey: "disputed" };
    const episodes = [
      episode("b", "failed", 10, { ...metadata, experimentArm: "baseline" }),
      episode("c", "rescued", 11, { ...metadata, experimentArm: "candidate" }),
      episode("changed", "failed", 12, { ...metadata, experimentArm: arm, mechanismRevisionId: "r2" }),
      episode("repeat", "rescued", 13, { ...metadata, experimentArm: arm }),
    ];
    for (const ordered of [episodes, [...episodes].reverse()]) {
      const view = buildGuardianRsiExperimentView({ stats, episodes: ordered, workflowId: "wf-1", detailPath: item => `/detail/${item.episodeId}` });
      expect(view.pairedComparison).toMatchObject({ pairs: [], pairCount: 0, comparablePairCount: 0, baselineWins: 0, candidateWins: 0, ties: 0, effect: null, confidenceInterval: null });
      expect(view.assignment.source).toBe("inconsistent");
      expect(view.references.episodeRefs.map(ref => ref.episodeId)).toEqual(ordered.map(item => item.episodeId));
      expect(view.cohorts[arm].sampleSize).toBe(3);
    }
  });

  it("computes wins and CI only from unaffected keys, even if the conflicting revision has no settled outcome", () => {
    const observation = (id: string, pairKey: string, arm: "baseline" | "candidate", outcome: "rescued" | "failed", time: number) =>
      episode(id, outcome, time, { ...binding, pairKey, experimentArm: arm, mechanismRevisionId: `${arm}:r1` });
    const clean = [
      observation("a-base", "a", "baseline", "failed", 10), observation("a-candidate", "a", "candidate", "rescued", 11),
      observation("b-base", "b", "baseline", "rescued", 12), observation("b-candidate", "b", "candidate", "rescued", 13),
      observation("a-repeat", "a", "baseline", "rescued", 14), // Same revision: earliest eligible observation still wins.
    ];
    const disputed = [
      observation("bad-base", "bad", "baseline", "rescued", 10), observation("bad-candidate", "bad", "candidate", "failed", 11),
      { ...episode("bad-proposal", "failed", 12, { ...binding, pairKey: "bad", experimentArm: "candidate", mechanismRevisionId: "candidate:r2" }),
        phase: "proposed", resolution: "not-applied", applied: false, succeeded: false } as const,
    ];
    const project = (episodes: GuardianRepairEpisode[]) => buildGuardianRsiExperimentView({ stats, episodes, workflowId: "wf-1", detailPath: item => `/detail/${item.episodeId}` });
    const mixed = project([...clean, ...disputed]);
    expect(mixed.pairedComparison).toMatchObject({ pairCount: 2, comparablePairCount: 2, candidateWins: 1, baselineWins: 0, ties: 1, effect: 0.5, confidenceInterval: { method: "paired-normal" } });
    expect(mixed.pairedComparison).toEqual(project(clean).pairedComparison);
    expect(mixed.references.episodeRefs).toHaveLength(clean.length + disputed.length);
  });

  it("keeps multiple explicit pairs and rejects conflicting revisions within one arm", () => {
    const episodes = [
      episode("base-1", "failed", 10, { experimentArm: "baseline", pairKey: "pair-1", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r1" }),
      episode("candidate-1", "rescued", 11, { experimentArm: "candidate", pairKey: "pair-1", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "candidate:r1" }),
      episode("base-2", "failed", 12, { experimentArm: "baseline", pairKey: "pair-2", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "baseline:r1" }),
      episode("candidate-2", "failed", 13, { experimentArm: "candidate", pairKey: "pair-2", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "candidate:r1" }),
    ];
    const view = buildGuardianRsiExperimentView({ stats, episodes, workflowId: "wf-1", generatedAt: 456, detailPath: item => `/detail/${item.episodeId}` });
    expect(view.pairedComparison.comparablePairCount).toBe(2);
    expect(view.assignment).toMatchObject({ source: "episode-evidence", recorded: true, consistent: true });

    const conflicting = buildGuardianRsiExperimentView({
      stats,
      episodes: [...episodes, episode("candidate-3", "rescued", 14, {
        experimentArm: "candidate", pairKey: "pair-3", experimentId: "exp-1", manifestDigest: `sha256:${"a".repeat(64)}`, mechanismRevisionId: "candidate:r2",
      })],
      workflowId: "wf-1", generatedAt: 456, detailPath: item => `/detail/${item.episodeId}`,
    });
    expect(conflicting.assignment).toMatchObject({ source: "inconsistent", recorded: false, consistent: false });
  });

  it("computes observed cohorts and deterministic paired comparison only from explicit metadata", () => {
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: [
        episode("base", "failed", 10, {
          experimentArm: "baseline", mechanismRevisionId: "r1", experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
          artifactRefs: ["sha256:artifact-a"], traceRefs: ["trace:base"],
        }),
        episode("candidate", "rescued", 20, {
          arm: "candidate", mechanismRevisionId: "r1", experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
          artifactRefs: ["sha256:artifact-a", "sha256:artifact-b"], traceRefs: ["trace:candidate"],
        }),
        episode("holdout", "rescued", 30, {
          experimentArm: "holdout", mechanismRevisionId: "r1", experimentId: "exp-2026-12-31", manifestDigest: `sha256:${"a".repeat(64)}`,
        }),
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
    expect(view.pairedComparison.confidenceInterval).toBeNull();
    expect(view.references.artifactRefs).toEqual(["sha256:artifact-a", "sha256:artifact-b"]);
    expect(view.references.traceRefs).toEqual([
      { episodeId: "base", refs: ["trace:base"] },
      { episodeId: "candidate", refs: ["trace:candidate"] },
    ]);
    expect(view.deterministic).toBe(true);
    expect(view.scope.workflowId).toBe("wf-1");
  });

  it("keeps the shared 128/129/256 identifier boundaries through projection", () => {
    for (const length of [128, 129, 256]) {
      const experimentId = `e${"x".repeat(length - 1)}`;
      const mechanismRevisionId = `r${"x".repeat(length - 1)}`;
      const manifestDigest = `sha256:${"a".repeat(64)}`;
      const view = buildGuardianRsiExperimentView({
        stats,
        episodes: [
          episode(`base-${length}`, "failed", 10, { experimentArm: "baseline", experimentId, manifestDigest, mechanismRevisionId }),
          episode(`candidate-${length}`, "rescued", 11, { experimentArm: "candidate", experimentId, manifestDigest, mechanismRevisionId }),
        ],
        workflowId: "wf-1",
        generatedAt: 456,
        detailPath: item => `/detail/${item.episodeId}`,
      });
      expect(view.assignment.experimentId).toBe(experimentId);
      expect(view.assignment.mechanismRevisionIds).toEqual([mechanismRevisionId]);
      expect(view.assignment.recorded).toBe(true);
    }
  });
});
