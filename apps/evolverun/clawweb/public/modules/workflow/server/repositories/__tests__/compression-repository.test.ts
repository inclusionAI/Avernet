import { describe, expect, it, vi } from "vitest";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { CompressionRepository, normalizeCompressionEvidence } from "../compression-repository.js";

function row(id: number, flowId: string, payload: unknown, eventId = `EVT-${id}`) {
  return {
    id,
    event_id: eventId,
    flow_id: flowId,
    workflow_id: "wf-1",
    node_id: "agent",
    event_type: "node.completed",
    producer: "controller",
    event_seq: id,
    occurred_at_ms: 1_700_000_000_000 + id,
    payload_json: JSON.stringify(payload),
  };
}

function database(rows: unknown[]): IDatabase {
  return {
    dbType: "sqlite",
    dialect: {} as IDatabase["dialect"],
    query: vi.fn(async () => rows),
    exec: vi.fn(),
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
}

function databaseByQuery(eventRows: unknown[], runRows: unknown[]): IDatabase {
  return {
    dbType: "sqlite",
    dialect: {} as IDatabase["dialect"],
    query: vi.fn(async (sql: unknown) => String(sql).includes("FROM flow_runs") ? runRows : eventRows),
    exec: vi.fn(),
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
}

describe("CompressionRepository", () => {
  it("flattens nested v1 stats, session summary, and phases into safe events", async () => {
    const payload = {
      evidence: {
        compression: {
          schemaVersion: "context-compression/v1",
          prompt: "raw prompt must never be returned",
          output: "raw output must never be returned",
          session: "raw session content must never be returned",
          structuredContext: {
            stats: {
              inputTokens: 1_000,
              outputTokens: 600,
              ratio: 0.6,
              durationMs: 14,
              algorithmId: "priority-evict",
              stepsApplied: ["dedup", "priority-evict"],
              prompt: "nested prompt must never be returned",
            },
            session: {
              summary: {
                inputTokens: 900,
                outputTokens: 500,
                compressionRatio: 0.55,
                messagesEvicted: 4,
                summary: "session summary text must never be returned",
              },
              phases: [
                {
                  name: "tool-output-prepass",
                  inputTokens: 900,
                  outputTokens: 700,
                  durationMs: 5,
                  output: "phase output must never be returned",
                },
                {
                  phase: "sliding-window",
                  inputTokens: 700,
                  outputTokens: 500,
                  wasCompressed: true,
                },
              ],
            },
          },
        },
      },
    };

    const events = await new CompressionRepository(database([row(1, "flow-1", payload)])).listByFlowId("flow-1");

    expect(events.events).toHaveLength(4);
    expect(events.events.map((event) => event.compression.source)).toEqual([
      "structuredContext.stats",
      "session.summary",
      "session.phase",
      "session.phase",
    ]);
    expect(events.events[0]).toMatchObject({
      eventId: "EVT-1",
      inputTokens: 1_000,
      outputTokens: 600,
      compressionRatio: 0.6,
      algorithmId: "priority-evict",
      stepsApplied: ["dedup", "priority-evict"],
    });
    expect(events.events[2]).toMatchObject({ phase: "tool-output-prepass", inputTokens: 900, outputTokens: 700 });
    expect(events.events[3]).toMatchObject({ phase: "sliding-window", wasCompressed: true });
    expect(JSON.stringify(events)).not.toContain("raw prompt must never be returned");
    expect(JSON.stringify(events)).not.toContain("raw output must never be returned");
    expect(JSON.stringify(events)).not.toContain("raw session content must never be returned");
    expect(JSON.stringify(events)).not.toContain("session summary text must never be returned");
  });

  it("adapts the real ClawMind nested v1 envelope and derives effective metadata", async () => {
    const payload = {
      evidence: {
        compression: {
          schemaVersion: 1,
          structuredContext: {
            history: "structured",
            includedNodeOutputs: 7,
            compressed: true,
            stats: {
              inputTokens: 18_340,
              outputTokens: 9_310,
              ratio: 0.507,
              durationMs: 42,
              wasCompressed: true,
              effectiveInPrompt: true,
              stepsApplied: ["exact", "typed", "pointer"],
              evictedNodeCount: 2,
              truncatedNodeCount: 1,
            },
          },
          session: {
            phaseCount: 2,
            compressedCount: 1,
            skippedCount: 1,
            errorCount: 0,
            phases: [
              {
                source: "hook",
                kind: "hook",
                phase: "before_prompt_build",
                status: "compressed",
                action: "compressed",
                inputTokens: 4_820,
                outputTokens: 2_100,
                toolResultsCompressed: 1,
                wasCompressed: true,
              },
              {
                source: "executor",
                kind: "compaction",
                phase: "pre-run",
                status: "skipped",
                skipReason: "under-budget",
                inputTokens: 400,
              },
            ],
          },
        },
      },
    };

    const events = await new CompressionRepository(database([row(1, "flow-real", payload)])).listByFlowId("flow-real");

    expect(events.events).toHaveLength(3);
    expect(events.events[0]).toMatchObject({
      schemaVersion: "1",
      algorithmId: "pipeline:exact+typed+pointer",
      inputTokens: 18_340,
      outputTokens: 9_310,
      effectiveInPrompt: true,
      primary: true,
    });
    expect(events.events[1]).toMatchObject({
      phase: "before_prompt_build",
      status: "compressed",
      inputTokens: 4_820,
      outputTokens: 2_100,
      toolResultsCompressed: 1,
    });
    expect(events.events[2]).toMatchObject({
      phase: "pre-run",
      status: "skipped",
      skipReason: "under-budget",
    });
  });

  it("normalizes safe fields without copying arbitrary nested content", () => {
    const normalized = normalizeCompressionEvidence({
      evidence: {
        compression: {
          schemaVersion: "context-compression/v1",
          structuredContext: {
            stats: { input_tokens: "120", output_tokens: "80", algorithm: "dedup" },
            session: { summary: { text: "do not copy", totalSavedTokens: 40 } },
          },
          secret: { prompt: "do not copy" },
        },
      },
    });

    expect(normalized).toHaveLength(2);
    expect(normalized[0].values).toMatchObject({ inputTokens: 120, outputTokens: 80, algorithmId: "dedup" });
    expect(normalized[1].values).toMatchObject({ savedTokens: 40 });
    expect(JSON.stringify(normalized)).not.toContain("do not copy");
    expect(normalized.filter((source) => source.primary)).toHaveLength(1);
  });

  it("supports nested metric containers and map-shaped phases without exposing content", () => {
    const normalized = normalizeCompressionEvidence({
      evidence: {
        compression: {
          structuredContext: {
            stats: {
              compression: {
                schemaVersion: "context-compression/v1",
                inputTokens: 1_000,
                algorithmId: "stats-v1",
                prompt: "nested prompt must not escape",
              },
            },
            session: {
              summary: {
                stats: { outputTokens: 700 },
                compression: { savedTokens: 300, durationMs: 18 },
                text: "summary text must not escape",
              },
              phases: {
                prepass: {
                  metrics: { inputTokens: 500, outputTokens: 450, algorithmId: "prepass-v1" },
                  output: "phase output must not escape",
                },
                summary: {
                  compression: { inputTokens: 450, outputTokens: 300, algorithmId: "summary-v1" },
                },
              },
            },
          },
        },
      },
    });

    expect(normalized).toHaveLength(4);
    expect(normalized[0].values).toMatchObject({
      schemaVersion: "context-compression/v1",
      inputTokens: 1_000,
      algorithmId: "stats-v1",
    });
    expect(normalized[1].values).toMatchObject({ outputTokens: 700, savedTokens: 300, durationMs: 18 });
    expect(normalized[2].values).toMatchObject({ phase: "prepass", inputTokens: 500, outputTokens: 450, algorithmId: "prepass-v1" });
    expect(normalized[3].values).toMatchObject({ phase: "summary", inputTokens: 450, outputTokens: 300, algorithmId: "summary-v1" });
    expect(JSON.stringify(normalized)).not.toContain("nested prompt must not escape");
    expect(JSON.stringify(normalized)).not.toContain("summary text must not escape");
    expect(JSON.stringify(normalized)).not.toContain("phase output must not escape");
  });

  it("includes phase algorithms in comparison without double-counting aggregate sources", async () => {
    const db = database([
      row(1, "flow-1", {
        evidence: {
          compression: {
            inputTokens: 1_000,
            outputTokens: 700,
            algorithmId: "pipeline",
            structuredContext: {
              stats: { inputTokens: 1_000, outputTokens: 700, algorithmId: "pipeline" },
              session: {
                phases: [
                  { phase: "dedup", inputTokens: 1_000, outputTokens: 850, algorithmId: "dedup", wasCompressed: true },
                  { phase: "summary", inputTokens: 850, outputTokens: 700, algorithmId: "summary", wasCompressed: true },
                ],
              },
            },
          },
        },
      }),
    ]);

    const overview = await new CompressionRepository(db).listOverview({ workflowId: "wf-1" });

    expect(overview.summary.algorithms).toEqual([
      expect.objectContaining({ algorithmId: "dedup", count: 1, flowCount: 1, inputTokens: 1_000, outputTokens: 850 }),
      expect.objectContaining({ algorithmId: "pipeline", count: 1, flowCount: 1, inputTokens: 1_000, outputTokens: 700 }),
      expect.objectContaining({ algorithmId: "summary", count: 1, flowCount: 1, inputTokens: 850, outputTokens: 700 }),
    ]);
  });

  it("provides algorithm comparison metrics and flowCount for overview queries", async () => {
    const db = database([
      row(1, "flow-1", {
        evidence: { compression: { inputTokens: 100, outputTokens: 60, savedTokens: 40, ratio: 0.6, durationMs: 10, algorithmId: "dedup", wasCompressed: true, effectiveInPrompt: true } },
      }),
      row(2, "flow-2", {
        evidence: { compression: { inputTokens: 200, outputTokens: 100, savedTokens: 100, compressionRatio: 0.5, durationMs: 30, algorithmId: "dedup", fallbackReason: "under-budget" } },
      }),
      row(3, "flow-3", {
        evidence: { compression: { inputTokens: 50, outputTokens: 40, ratio: 0.8, durationMs: 8, algorithmId: "truncate", wasCompressed: true } },
      }),
    ]);

    const overview = await new CompressionRepository(db).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      eventCount: 3,
      flowCount: 3,
      compressedCount: 2,
      effectiveEventCount: 1,
      fallbackCount: 1,
      inputTokens: 350,
      outputTokens: 200,
      savedTokens: 150,
      p50DurationMs: 10,
      p95DurationMs: 30,
    });
    expect(overview.summaryTruncated).toBe(false);
    expect(overview.summary.instances).toEqual([
      expect.objectContaining({ flowId: "flow-3", eventCount: 1, inputTokens: 50, outputTokens: 40, compressedCount: 1 }),
      expect.objectContaining({ flowId: "flow-2", eventCount: 1, fallbackCount: 1 }),
      expect.objectContaining({ flowId: "flow-1", eventCount: 1, inputTokens: 100, outputTokens: 60, compressedCount: 1 }),
    ]);
    expect(overview.summary.algorithms).toEqual([
      expect.objectContaining({
        algorithmId: "dedup",
        count: 2,
        flowCount: 2,
        inputTokens: 300,
        outputTokens: 160,
        savedTokens: 140,
        averageRatio: 0.55,
        averageDurationMs: 20,
        compressedCount: 1,
        effectiveCount: 1,
        fallbackCount: 1,
      }),
      expect.objectContaining({
        algorithmId: "truncate",
        count: 1,
        flowCount: 1,
        inputTokens: 50,
        outputTokens: 40,
        savedTokens: 10,
        averageRatio: 0.8,
        averageDurationMs: 8,
        compressedCount: 1,
      }),
    ]);
  });
  it("prefers projected observations and keeps unprojected legacy evidence visible", async () => {
    const payload = {
      evidence: {
        compression: {
          structuredContext: { stats: { inputTokens: 100, outputTokens: 50, algorithmId: "legacy" } },
          session: { phases: [{ phase: "before_prompt_build", inputTokens: 80, outputTokens: 40, algorithmId: "legacy-phase" }] },
        },
      },
    };
    const observation = {
      id: 9,
      observation_id: "obs-1",
      event_id: "EVT-1",
      event_seq: 1,
      flow_id: "flow-1",
      workflow_id: "wf-1",
      node_id: "agent",
      origin_bot_id: null,
      producer: "clawmind",
      phase: "structured-context",
      algorithm_id: "projected",
      algorithm_version: "v1",
      schema_version: "context-compression/v1",
      status: "compressed",
      input_tokens: 120,
      output_tokens: 60,
      saved_tokens: 60,
      compression_ratio: 0.5,
      duration_ms: 4,
      input_messages: null,
      output_messages: null,
      effective_in_prompt: 1,
      was_compressed: 1,
      fallback: 0,
      fallback_reason: null,
      skip_reason: null,
      steps_applied_json: '["dedup"]',
      occurred_at_ms: 1_700_000_000_009,
    };
    const legacy = row(1, "flow-1", payload, "EVT-1");
    const db = databaseByQuery([legacy], []);
    vi.mocked(db.query).mockImplementation(async (sql: unknown) => {
      const text = String(sql);
      if (text.includes("workflow_compression_observations")) return [observation];
      return [legacy];
    });

    const result = await new CompressionRepository(db).listByFlowId("flow-1");

    expect(result.events).toHaveLength(2);
    expect(result.events).toEqual([
      expect.objectContaining({ algorithmId: "legacy-phase", phase: "before_prompt_build" }),
      expect.objectContaining({ algorithmId: "projected", source: "observation", primary: true }),
    ]);
  });

  it("keeps unobserved workflow runs in coverage and instance rollups", async () => {
    const eventRows = [row(1, "flow-observed", {
      evidence: { compression: { inputTokens: 100, outputTokens: 60, ratio: 0.6, durationMs: 10, algorithmId: "dedup" } },
    })];
    const runRows = [
      { flow_id: "flow-observed", workflow_id: "wf-1", status: "succeeded", started_at: 1_700_000_000, origin_bot_id: null },
      { flow_id: "flow-unobserved", workflow_id: "wf-1", status: "failed", started_at: 1_700_000_001, origin_bot_id: null },
    ];

    const overview = await new CompressionRepository(databaseByQuery(eventRows, runRows)).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      totalRunCount: 2,
      observedFlowCount: 1,
      unobservedRunCount: 1,
    });
    expect(overview.summary.instances).toEqual([
      expect.objectContaining({ flowId: "flow-unobserved", observed: false, eventCount: 0 }),
      expect.objectContaining({ flowId: "flow-observed", observed: true, eventCount: 1 }),
    ]);
  });

  it("aggregates the full filtered window and exposes one row per run instance", async () => {
    const db = database([
      row(1, "flow-1", { evidence: { compression: { inputTokens: 100, outputTokens: 60, ratio: 0.6, durationMs: 10, algorithmId: "dedup", effectiveInPrompt: true } } }),
      row(2, "flow-2", { evidence: { compression: { inputTokens: 200, outputTokens: 100, ratio: 0.5, durationMs: 30, algorithmId: "truncate" } } }),
      row(3, "flow-3", { evidence: { compression: { inputTokens: 300, outputTokens: 150, ratio: 0.5, durationMs: 50, algorithmId: "dedup", fallbackReason: "under-budget" } } }),
    ]);

    const overview = await new CompressionRepository(db).listOverview({ workflowId: "wf-1", limit: 1 });

    expect(overview.events).toHaveLength(1);
    expect(overview.summary.eventCount).toBe(3);
    expect(overview.summary.flowCount).toBe(3);
    expect(overview.summary.p50DurationMs).toBe(30);
    expect(overview.summary.p95DurationMs).toBe(50);
    expect(overview.summary.instances.map((instance) => instance.flowId)).toEqual(["flow-3", "flow-2", "flow-1"]);
    expect(overview.summary.instances[0]).toMatchObject({
      flowId: "flow-3",
      algorithmIds: ["dedup"],
      savedTokens: 150,
      fallbackCount: 1,
    });
    expect(overview.summaryTruncated).toBe(false);
  });

});
