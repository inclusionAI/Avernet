import { describe, expect, it } from "vitest";
import { projectCompressionObservations } from "../../../../clawevolve/server/repositories/context-compression-observation-projector.js";
import { baseMs, digestA, sqliteFixture } from "./compression-repository-fixture.js";

describe("CompressionRepository arm totals", () => {
  it("requires each metric to be complete within its own arm, independently of the page and other arms", async () => {
    const f = sqliteFixture();
    try {
      f.run("baseline-flow", "wf-1", null);
      f.run("experiment-flow", "wf-1", null);
      f.evidence("baseline-flow", "wf-1", "baseline-complete", 1, baseMs, { structuredContext: { stats: {
        arm: "baseline", inputTokens: 100, outputTokens: 50, savedTokens: 45,
        rawSavedTokens: 40, netSavedTokens: -8, ratio: 0.5, durationMs: 12, effectiveInPrompt: true,
      } } });
      f.evidence("baseline-flow", "wf-1", "baseline-zero", 2, baseMs + 1, { structuredContext: { stats: {
        arm: "baseline", inputTokens: 0, outputTokens: 0, savedTokens: 0,
        rawSavedTokens: 0, netSavedTokens: 0, ratio: 0, durationMs: 0,
      } } });
      f.evidence("experiment-flow", "wf-1", "experiment-complete", 1, baseMs + 2, { structuredContext: { stats: {
        arm: "experiment", inputTokens: 75, outputTokens: 25, savedTokens: 50,
        rawSavedTokens: 55, netSavedTokens: 48, ratio: 0.5, durationMs: 10,
      } } });
      const partial = {
        // Root metrics remain primary for overall totals but must not hide the labeled observation.
        arm: "baseline", inputTokens: 250, outputTokens: 100, savedTokens: 140, rawSavedTokens: 150, netSavedTokens: 90,
        stats: { outputTokens: 95, savedTokens: 80, rawSavedTokens: 75, netSavedTokens: 70, ratio: 0.9, durationMs: 9 },
        structuredContext: { stats: { arm: "experiment", inputTokens: 25, fallback: true } },
      };
      f.evidence("experiment-flow", "wf-1", "experiment-partial", 2, baseMs + 3, partial);
      const journalOnly = await f.repo.listOverview({ workflowId: "wf-1", limit: 1 });
      await projectCompressionObservations(f.db, {
        eventId: "experiment-partial", payloadDigest: digestA, eventSeq: 2, occurredAtMs: baseMs + 3,
        flowId: "experiment-flow", workflowId: "wf-1", nodeId: "agent", eventType: "node.completed",
        producer: "controller", payload: { evidence: { compression: partial } },
      });
      const { events: detail } = await f.repo.listByFlowId("experiment-flow");
      // Confirm the actual projection had legacy fallback data. It may remain
      // in detail, but must not fill holes in the arm comparison.
      expect(detail.find((event) => event.arm === "experiment" && event.fallback)).toMatchObject({
        inputTokens: 25, outputTokens: 100, savedTokens: 0, compressionRatio: 4,
      });

      const overview = await f.repo.listOverview({ workflowId: "wf-1", limit: 1 });
      expect(overview.summary.armSummaries).toEqual(journalOnly.summary.armSummaries);
      expect(overview.events).toHaveLength(1);
      expect(overview.summary).toMatchObject({
        sourceEventCount: 5, metricEventCount: 4,
        inputTokens: 425, outputTokens: 175, savedTokens: 235, rawSavedTokens: 245, netSavedTokens: 130,
      });
      expect(overview.summary.armSummaries).toEqual([
        {
          arm: "baseline", eventCount: 2, flowCount: 1, effectiveCount: 1, fallbackCount: 0,
          inputTokens: 100, outputTokens: 50, savedTokens: 45, rawSavedTokens: 40, netSavedTokens: -8,
          averageRatio: 0.25, averageDurationMs: 6,
        },
        {
          arm: "experiment", eventCount: 2, flowCount: 1, effectiveCount: 0, fallbackCount: 1,
          inputTokens: 100, outputTokens: null, savedTokens: null, rawSavedTokens: null, netSavedTokens: null,
          averageRatio: null, averageDurationMs: null,
        },
      ]);
    } finally {
      await f.db.close();
    }
  });

  it("preserves per-event legacy savings without deriving raw or net savings", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", null);
      f.evidence("run", "wf-1", "missing-raw", 1, baseMs, { structuredContext: { stats: {
        arm: "experiment", inputTokens: 40, outputTokens: 25, netSavedTokens: -1, ratio: 0.5, durationMs: 2,
      } } });
      f.evidence("run", "wf-1", "missing-net", 2, baseMs + 1, { structuredContext: { stats: {
        arm: "experiment", inputTokens: 10, outputTokens: 15, rawSavedTokens: 30, ratio: 0.5,
        prefixCacheDestructionLoss: 2, contextAssemblyRetryCost: 2, replayCallCost: 2, humanWaitCost: 2,
      } } });

      const { summary } = await f.repo.listOverview();
      expect(summary).toMatchObject({ inputTokens: 50, outputTokens: 40, savedTokens: 15, rawSavedTokens: null, netSavedTokens: null });
      expect(summary.armSummaries).toEqual([
        {
          arm: "experiment", eventCount: 2, flowCount: 1, effectiveCount: 0, fallbackCount: 0,
          inputTokens: 50, outputTokens: 40, savedTokens: 15, rawSavedTokens: null, netSavedTokens: null,
          averageRatio: 0.5, averageDurationMs: null,
        },
      ]);
    } finally {
      await f.db.close();
    }
  });
});
