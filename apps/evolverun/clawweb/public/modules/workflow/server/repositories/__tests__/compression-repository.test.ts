import Database from "better-sqlite3";
import { describe, expect, it, vi } from "vitest";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { readCompressionFieldParity } from "../../../shared/compression-field-parity.js";
import { CompressionRepository, normalizeCompressionEvidence } from "../compression-repository.js";

const digestA = "ab".repeat(32);
const digestB = "cd".repeat(32);
const matchDigests = { structured: digestA, prompt: digestA, finalRequest: digestA };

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
    query: vi.fn(async (sql: unknown) => String(sql).includes("FROM workflow_run_evidence_events") ? rows : []),
    exec: vi.fn(),
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
}

function databaseByQuery(eventRows: unknown[], runRows: unknown[]): IDatabase {
  return {
    dbType: "sqlite",
    dialect: {} as IDatabase["dialect"],
    query: vi.fn(async (sql: unknown) => String(sql).includes("FROM flow_runs") ? runRows
      : String(sql).includes("FROM workflow_run_evidence_events") ? eventRows : []),
    exec: vi.fn(),
    transaction: vi.fn(),
    close: vi.fn(),
  } as unknown as IDatabase;
}

describe("CompressionRepository", () => {
  it("drops malformed or contradictory parity rows without treating invalid digests as missing", () => {
    const partial = { structured: digestA, prompt: digestB };
    const evidence = [
      { field: "-invalid-field", status: "match", layerDigests: matchDigests },
      { field: "invalid-consumer", consumer: "private text", status: "match", layerDigests: matchDigests },
      { field: "false-match", status: "match", layerDigests: { ...partial, finalRequest: digestB } },
      { field: "false-mismatch", status: "mismatch", layerDigests: matchDigests },
      { field: "partial-mismatch", status: "mismatch", layerDigests: partial },
      { field: "false-unavailable", status: "unavailable", layerDigests: matchDigests },
      { field: "uppercase-digest", status: "unavailable", layerDigests: { structured: digestA.toUpperCase() } },
      { field: "short-digest", status: "unavailable", layerDigests: { structured: digestA.slice(1) } },
      { field: "null-digest", status: "unavailable", layerDigests: { structured: null } },
      { field: "unknown-layer", status: "unavailable", layerDigests: { session: digestB } },
      { field: "missing-digest-map", status: "unavailable" },
      { field: "duplicates", status: "match", layerDigests: matchDigests },
      { field: "duplicates", status: "unavailable", layerDigests: {} },
      { field: "extra-key", status: "match", layerDigests: matchDigests, path: ["private"] },
      { field: "partial", status: "unavailable", layerDigests: partial },
      { field: "not-observed", status: "unavailable", layerDigests: {} },
    ];
    const normalize = (stats: unknown) => normalizeCompressionEvidence({ evidence: { compression: {
      structuredContext: { stats },
    } } });
    expect(normalize({ inputTokens: 25, outputTokens: 25, evidence })[0].values.evidenceFields).toEqual([
      { field: "partial", status: "unavailable", missingLayers: ["finalRequest"] },
      { field: "not-observed", status: "unavailable", missingLayers: ["structured", "prompt", "finalRequest"] },
    ]);
    expect(normalize({ evidence })).toEqual([]);
  });

  it("bounds parity parsing to the first 32 rows and reads only sanitized rows in the shared API", () => {
    const evidence = Array.from({ length: 33 }, (_, i) => ({ field: `field-${i}`, status: "match", layerDigests: matchDigests }));
    const [source] = normalizeCompressionEvidence({ evidence: { compression: {
      structuredContext: { stats: { inputTokens: 10, outputTokens: 10, evidence } },
    } } });
    const expected = evidence.slice(0, 32).map(({ field }) => ({ field, status: "match", missingLayers: [] }));
    expect(source.values.evidenceFields).toEqual(expected);
    expect(readCompressionFieldParity(evidence)).toEqual([]);
    expect(readCompressionFieldParity([...expected, { field: "overflow", status: "match", missingLayers: [] }])).toEqual(expected);
    expect(readCompressionFieldParity([
      { field: "false-match", status: "match", missingLayers: ["structured"] },
      { field: "false-unavailable", status: "unavailable", missingLayers: [] },
      { field: "unknown-layer", status: "unavailable", missingLayers: ["session"] },
      { field: "duplicate-layer", status: "unavailable", missingLayers: ["prompt", "prompt"] },
      { field: "safe", status: "unavailable", missingLayers: ["finalRequest"], layerDigests: matchDigests },
    ])).toEqual([{ field: "safe", status: "unavailable", missingLayers: ["finalRequest"] }]);
  });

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
              steps: [
                { stepId: "configured-step-1", technique: "dedup", inputTokens: 1000, outputTokens: 650,
                  durationMs: 0, triggeredRules: ["configured", "private-rule"], output: "raw step output" },
                { stepId: "overflow", technique: "priority-evict", inputTokens: 650, outputTokens: 600, durationMs: 14 },
                { stepId: "private-step", technique: "private-technique", inputTokens: -1, outputTokens: 2.5,
                  durationMs: 100_000_000, triggeredRules: ["private-rule"] },
              ],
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
    expect(events.events[0].compression.steps).toEqual([
      { stepId: "configured-step-1", technique: "dedup", inputTokens: 1000, outputTokens: 650,
        durationMs: 0, triggeredRules: ["configured"] },
      { stepId: "overflow", technique: "priority-evict", inputTokens: 650, outputTokens: 600, durationMs: 14 },
    ]);
    expect(JSON.stringify(events)).not.toMatch(/raw step output|private-step|private-technique|private-rule/);
    expect(events.events.slice(1).every((event) => event.compression.steps === undefined)).toBe(true);
    expect(events.events[2]).toMatchObject({ phase: "tool-output-prepass", inputTokens: 900, outputTokens: 700 });
    expect(events.events[3]).toMatchObject({ phase: "sliding-window", wasCompressed: true });
    expect(JSON.stringify(events)).not.toContain("raw prompt must never be returned");
    expect(JSON.stringify(events)).not.toContain("raw output must never be returned");
    expect(JSON.stringify(events)).not.toContain("raw session content must never be returned");
    expect(JSON.stringify(events)).not.toContain("session summary text must never be returned");
  });

  it("takes detailed steps only from the structured context stats, not legacy root stats", () => {
    const step = { stepId: "configured-step-1", technique: "dedup", inputTokens: 10, outputTokens: 5 };
    const stats = { inputTokens: 10, outputTokens: 5, steps: [step] };
    const both = normalizeCompressionEvidence({ evidence: { compression: {
      structuredContext: { stats }, stats: { steps: [] },
    } } });
    expect(both.find((item) => item.source === "structuredContext.stats")?.values.steps).toEqual([step]);
    const legacy = normalizeCompressionEvidence({ evidence: { compression: { stats } } });
    expect(legacy.length).toBeGreaterThan(0);
    expect(legacy.every((item) => item.values.steps === undefined)).toBe(true);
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

  it("keeps aggregate token totals null when a primary event omits input or output tokens", async () => {
    const db = database([
      row(1, "flow-input-only", {
        evidence: { compression: { structuredContext: { stats: { inputTokens: 100, algorithmId: "input-only" } } } },
      }),
      row(2, "flow-output-only", {
        evidence: { compression: { structuredContext: { stats: { outputTokens: 60, algorithmId: "output-only" } } } },
      }),
    ]);

    const overview = await new CompressionRepository(db).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      sourceEventCount: 2,
      metricEventCount: 2,
      inputTokens: null,
      outputTokens: null,
      savedTokens: null,
    });
  });

  it("counts source and primary metric events separately without adding detail or phase rows to primary totals", async () => {
    const db = database([
      row(1, "flow-1", {
        evidence: {
          compression: {
            structuredContext: {
              stats: { inputTokens: 100, outputTokens: 60, savedTokens: 40, algorithmId: "pipeline" },
            },
            session: {
              summary: { inputTokens: 900, outputTokens: 100, savedTokens: 800, algorithmId: "summary" },
              phases: [{ phase: "detail", inputTokens: 700, outputTokens: 50, savedTokens: 650, algorithmId: "phase" }],
            },
          },
        },
      }),
    ]);

    const overview = await new CompressionRepository(db).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      eventCount: 3,
      sourceEventCount: 3,
      metricEventCount: 1,
      inputTokens: 100,
      outputTokens: 60,
      savedTokens: 40,
    });
    expect(overview.events).toEqual([
      expect.objectContaining({ source: "structuredContext.stats", primary: true }),
      expect.objectContaining({ source: "session.summary", primary: false }),
      expect.objectContaining({ source: "session.phase", primary: false }),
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
  it("keeps token aggregates unavailable when any primary event omits the required token field", async () => {
    const overview = await new CompressionRepository(database([
      row(1, "flow-missing-input", {
        evidence: { compression: { outputTokens: 60, algorithmId: "pipeline" } },
      }),
      row(2, "flow-missing-output", {
        evidence: { compression: { inputTokens: 100, algorithmId: "pipeline" } },
      }),
    ])).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      eventCount: 2,
      sourceEventCount: 2,
      metricEventCount: 2,
      inputTokens: null,
      outputTokens: null,
      savedTokens: null,
      tokensSaved: null,
    });
    expect(overview.summary.instances).toEqual(expect.arrayContaining([
      expect.objectContaining({ flowId: "flow-missing-input", inputTokens: null, outputTokens: 60, savedTokens: null }),
      expect.objectContaining({ flowId: "flow-missing-output", inputTokens: 100, outputTokens: null, savedTokens: null }),
    ]));
  });

  it("separates source-event counts and keeps phase detail out of primary token totals", async () => {
    const overview = await new CompressionRepository(database([
      row(1, "flow-phases", {
        evidence: {
          compression: {
            inputTokens: 100,
            outputTokens: 60,
            algorithmId: "pipeline",
            session: {
              phases: [
                { phase: "prepass", inputTokens: 1_000, outputTokens: 1, algorithmId: "prepass" },
              ],
            },
          },
        },
      }),
    ])).listOverview({ workflowId: "wf-1" });

    expect(overview.summary).toMatchObject({
      eventCount: 2,
      sourceEventCount: 2,
      metricEventCount: 1,
      inputTokens: 100,
      outputTokens: 60,
      savedTokens: 40,
    });
    expect(overview.summary.instances).toEqual([
      expect.objectContaining({ flowId: "flow-phases", eventCount: 1, inputTokens: 100, outputTokens: 60, savedTokens: 40 }),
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
      occurred_at_ms: 1_700_000_000_001,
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
      expect.objectContaining({ eventId: "EVT-1", algorithmId: "projected", source: "structuredContext.stats", primary: true }),
      expect.objectContaining({ algorithmId: "legacy-phase", phase: "before_prompt_build", primary: false }),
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

const baseMs = 1_700_000_000_000;
const projectionTable = `CREATE TABLE workflow_compression_observations (
  id INTEGER PRIMARY KEY, observation_id TEXT NOT NULL UNIQUE, event_id TEXT, event_seq INTEGER,
  flow_id TEXT NOT NULL, workflow_id TEXT NOT NULL, node_id TEXT, origin_bot_id TEXT,
  producer TEXT NOT NULL DEFAULT 'clawmind', phase TEXT, algorithm_id TEXT NOT NULL, algorithm_version TEXT,
  schema_version TEXT, status TEXT NOT NULL DEFAULT 'observed', input_tokens INTEGER, output_tokens INTEGER,
  saved_tokens INTEGER, compression_ratio REAL, duration_ms REAL, input_messages INTEGER, output_messages INTEGER,
  effective_in_prompt INTEGER, was_compressed INTEGER, fallback INTEGER, fallback_reason TEXT, skip_reason TEXT,
  steps_applied_json TEXT, metadata_json TEXT, occurred_at_ms INTEGER NOT NULL
)`;

function sqliteFixture() {
  // NOCASE mirrors a common deployed non-binary collation. The repository
  // must still match workflow IDs and Bot/Owner grants byte-for-byte.
  const raw = new Database(":memory:");
  raw.exec(`CREATE TABLE flow_runs (
    flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE NOT NULL,
    status TEXT NOT NULL DEFAULT 'succeeded', started_at INTEGER NOT NULL DEFAULT 1700000000,
    origin_bot_id TEXT COLLATE NOCASE
  );
  CREATE TABLE workflow_run_evidence_events (
    id INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, event_seq INTEGER NOT NULL,
    flow_id TEXT COLLATE NOCASE NOT NULL, workflow_id TEXT COLLATE NOCASE NOT NULL,
    node_id TEXT NOT NULL DEFAULT 'agent', event_type TEXT NOT NULL DEFAULT 'node.completed',
    producer TEXT NOT NULL DEFAULT 'controller', occurred_at_ms INTEGER NOT NULL, payload_json TEXT
  );
  ${projectionTable};`);
  const db = new SqliteDatabase(raw);
  return {
    raw, db, repo: new CompressionRepository(db),
    run(flowId: string, workflowId: string, origin: string | null) {
      raw.prepare("INSERT INTO flow_runs (flow_id, workflow_id, origin_bot_id) VALUES (?, ?, ?)").run(flowId, workflowId, origin);
    },
    evidence(flowId: string, workflowId: string, eventId: string, seq: number, at: number, compression?: unknown) {
      raw.prepare(`INSERT INTO workflow_run_evidence_events (flow_id, workflow_id, event_id, event_seq, occurred_at_ms, payload_json)
        VALUES (?, ?, ?, ?, ?, ?)`).run(flowId, workflowId, eventId, seq, at, JSON.stringify({ evidence: { compression } }));
    },
    observation(flowId: string, workflowId: string, eventId: string | null, seq: number, at: number, options: {
      id?: string; origin?: string; phase?: string; algorithm?: string; input?: number; output?: number;
      fallback?: boolean; metadata?: Record<string, unknown> | string;
    } = {}) {
      const { id = `obs-${eventId}`, origin = null, phase = "compression", algorithm = "projected", input = 100, output = 50,
        fallback = null, metadata = { source: "event" } } = options;
      raw.prepare(`INSERT INTO workflow_compression_observations (observation_id, event_id, event_seq, flow_id,
        workflow_id, node_id, origin_bot_id, phase, algorithm_id, input_tokens, output_tokens, fallback, metadata_json, occurred_at_ms)
        VALUES (?, ?, ?, ?, ?, 'agent', ?, ?, ?, ?, ?, ?, ?, ?)`)
        .run(id, eventId, seq, flowId, workflowId, origin, phase, algorithm, input, output,
          fallback == null ? null : Number(fallback), typeof metadata === "string" ? metadata : JSON.stringify(metadata), at);
    },
  };
}

const simpleLegacy = { inputTokens: 40, outputTokens: 25, algorithmId: "legacy" };

describe("CompressionRepository on SQLite", () => {
  it("authorizes detail, overview and coverage against exact trusted run identities, not projection origins", async () => {
    const f = sqliteFixture();
    try {
      f.run("allowed", "wf-1", "Bot:Owner");
      f.run("unobserved", "wf-1", "Bot:Owner");
      f.run("other-owner", "wf-1", "Bot:Other");
      f.run("case-origin", "wf-1", "bot:Owner");
      f.run("null-origin", "wf-1", null);
      f.run("empty-origin", "wf-1", "");
      f.run("other-workflow", "wf-2", "Bot:Owner");
      f.run("case-workflow", "WF-1", "Bot:Owner");
      f.evidence("allowed", "wf-1", "legacy-allowed", 1, baseMs + 1, simpleLegacy);
      f.observation("allowed", "wf-1", "allowed", 2, baseMs + 2);
      for (const [flow, workflow, origin] of [
        ["other-owner", "wf-1", undefined], // NULL projected origin is the P0 regression.
        ["case-origin", "wf-1", "Bot:Owner"], // A forged projected origin also cannot grant access.
        ["null-origin", "wf-1", "Bot:Owner"],
        ["empty-origin", "wf-1", "Bot:Owner"],
        ["missing-run", "wf-1", "Bot:Owner"],
        ["other-workflow", "wf-1", "Bot:Owner"],
        ["case-workflow", "wf-1", "Bot:Owner"],
        ["ALLOWED", "wf-1", "Bot:Owner"],
      ] as const) {
        f.evidence(flow, workflow, `legacy-${flow}`, 1, baseMs + 1, simpleLegacy);
        f.observation(flow, workflow, flow, 2, baseMs + 2, { origin });
        expect((await f.repo.listByFlowId(flow, { allowedBotOrigins: ["Bot:Owner"] })).events).toEqual([]);
      }
      const scope = { allowedBotOrigins: ["Bot:Owner"], workflowId: "wf-1" };
      const detail = await f.repo.listByFlowId("allowed", scope);
      expect(detail.events.map((event) => event.algorithmId)).toEqual(["legacy", "projected"]);
      const overview = await f.repo.listOverview(scope);
      expect(overview.events.map((event) => event.flowId)).toEqual(["allowed", "allowed"]);
      expect(overview.summary).toMatchObject({
        eventCount: 2, observedFlowCount: 1, totalRunCount: 2, unobservedRunCount: 1, inputTokens: 140, savedTokens: 65,
      });
      expect(overview.summary.instances.map((instance) => instance.flowId)).toEqual(["allowed", "unobserved"]);
      expect((await f.repo.listOverview({ ...scope, allowedBotOrigins: [] })).summary.totalRunCount).toBe(0);
      expect((await f.repo.listOverview({ ...scope, allowedBotOrigins: ["Bot:*"] })).summary.totalRunCount).toBe(3);
      expect((await f.repo.listOverview({ workflowId: "wf-1" })).summary.totalRunCount).toBe(6);

      // Compatibility with a deployment that has not provisioned the projection table.
      f.raw.exec("DROP TABLE workflow_compression_observations");
      const fallback = await f.repo.listOverview(scope);
      expect(fallback.events.map((event) => event.eventId)).toEqual(["legacy-allowed"]);
      expect(fallback.summary).toMatchObject({ eventCount: 1, totalRunCount: 2, inputTokens: 40 });
      expect((await f.repo.listByFlowId("other-owner", scope)).events).toEqual([]);
    } finally {
      await f.db.close();
    }
  });

  it("reconciles partial projections and repeated phases, preserving allowlisted metadata and one primary per envelope", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", "Bot:Owner");
      const steps = [{ stepId: "configured-step-1", technique: "dedup", inputTokens: 100, outputTokens: 60 }];
      f.evidence("run", "wf-1", "mixed", 1, baseMs, {
        structuredContext: { stats: { inputTokens: 100, outputTokens: 60, algorithmId: "pipeline", steps } },
        session: {
          summary: { inputTokens: 95, outputTokens: 55, algorithmId: "pipeline" },
          phases: [
            { phase: "step", source: "hook", kind: "prepass", action: "compressed", toolResultsCompressed: 2, inputTokens: 75, algorithmId: "step" },
            { phase: "step", source: "executor", hook: "after", messagesEvicted: 3, inputTokens: 60, algorithmId: "step" },
            { phase: "legacy", inputTokens: 50, algorithmId: "legacy-phase", prompt: "raw private phase data" },
          ],
        },
      });
      f.observation("run", "wf-1", "mixed", 1, baseMs, { id: "stats", algorithm: "pipeline", phase: "structured-context",
        input: 120, output: 60, fallback: true, metadata: { source: "structuredContext.stats", prompt: "raw private metadata" } });
      f.observation("run", "wf-1", "mixed", 1, baseMs, { id: "step1", phase: "step", algorithm: "step", input: 80, output: 60,
        metadata: { source: "session.phase", hook: "before", output: "raw private metadata" } });
      // Pre-upgrade phase metadata used the phase producer as source.
      f.observation("run", "wf-1", "mixed", 1, baseMs, { id: "step2", phase: "step", algorithm: "step", input: 60, output: 50,
        metadata: { source: "executor", kind: "compaction", action: "compressed" } });
      f.observation("run", "wf-1", "projected", 2, baseMs + 1, { id: "summary", phase: "session-summary", algorithm: "summary",
        input: 200, output: 105, metadata: { source: "session.summary" } });
      f.observation("run", "wf-1", "projected", 2, baseMs + 1, { id: "phase", phase: "step", algorithm: "step",
        input: 200, output: 150, metadata: { source: "session.phase" } });
      f.observation("run", "wf-1", null, 3, baseMs + 2, { id: "standalone", input: 20, output: 10, metadata: "not JSON" });

      const detail = await f.repo.listByFlowId("run");
      expect(detail.events).toHaveLength(8);
      expect(new Set(detail.events.map((event) => event.eventId)).size).toBe(8);
      expect(detail.events.slice(0, 5)).toEqual([
        expect.objectContaining({ eventId: "mixed", algorithmId: "pipeline", primary: true, inputTokens: 120, fallback: true, steps }),
        expect.objectContaining({ source: "session.summary", primary: false, inputTokens: 95 }),
        expect.objectContaining({ phase: "step", phaseSource: "hook", kind: "prepass", action: "compressed", hook: "before",
          toolResultsCompressed: 2, primary: false, inputTokens: 80 }),
        expect.objectContaining({ phase: "step", phaseSource: "executor", kind: "compaction", action: "compressed", hook: "after",
          messagesEvicted: 3, primary: false, inputTokens: 60 }),
        expect.objectContaining({ phase: "legacy", primary: false, inputTokens: 50 }),
      ]);
      expect(detail.events[0].compression.steps).toEqual(steps);
      expect(detail.events.slice(1).every((event) => event.compression.steps === undefined)).toBe(true);
      expect(detail.events.slice(5).map((event) => event.primary)).toEqual([true, false, true]);
      expect(JSON.stringify(detail)).not.toContain("raw private");
      const overview = await f.repo.listOverview({ limit: 8 });
      expect(overview.events.length).toBeGreaterThan(0);
      expect(overview.events.every((event) => event.compression.steps === undefined)).toBe(true);
      expect(overview.summary).toMatchObject({ eventCount: 8, inputTokens: 340, outputTokens: 175, savedTokens: 165, fallbackCount: 1 });
      expect(overview.summary.instances[0]).toMatchObject({ eventCount: 3, inputTokens: 340, fallbackCount: 1 });
      expect(overview.summary.algorithms).toEqual(expect.arrayContaining([
        expect.objectContaining({ algorithmId: "pipeline", count: 1, inputTokens: 120 }),
        expect.objectContaining({ algorithmId: "step", count: 3, inputTokens: 340 }),
      ]));
    } finally {
      await f.db.close();
    }
  });

  it("does not replace an unprojected namesake phase from another algorithm", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", "Bot:Owner");
      f.evidence("run", "wf-1", "event", 1, baseMs, {
        // Legacy journal envelopes can exceed the nested record parser's limit.
        prompt: "private ".repeat(40_000),
        session: { phases: [
          { phase: "repeated", algorithmId: "legacy", inputTokens: 100, hook: "before" },
          { phase: "repeated", algorithmId: "projected", inputTokens: 75, hook: "after" },
        ] },
      });
      f.observation("run", "wf-1", "event", 1, baseMs, { phase: "repeated", input: 80, metadata: { source: "session.phase" } });
      const page = await f.repo.listByFlowId("run");
      expect(page.events).toEqual([
        expect.objectContaining({ algorithmId: "legacy", hook: "before", inputTokens: 100, primary: true }),
        expect.objectContaining({ algorithmId: "projected", hook: "after", inputTokens: 80, primary: false }),
      ]);
      expect(JSON.stringify(page)).not.toContain("private");
    } finally {
      await f.db.close();
    }
  });

  it("returns adjacent pages in sequence or time order after deduplication and skips sparse evidence", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", null);
      for (let i = 1; i <= 140; i++) f.evidence("run", "wf-1", `empty-${i}`, i, baseMs + 1000);
      f.evidence("run", "wf-1", "first", 141, baseMs + 10, {
        ...simpleLegacy, session: { phases: [{ phase: "step", inputTokens: 30 }] },
      });
      f.observation("run", "wf-1", "first", 141, baseMs + 10);
      f.evidence("run", "wf-1", "second", 142, baseMs + 20, simpleLegacy);
      f.evidence("run", "wf-1", "third", 143, baseMs - 20, simpleLegacy);
      const flowPage = (offset: number) => f.repo.listByFlowId("run", { limit: 2, offset });
      const overviewPage = (offset: number) => f.repo.listOverview({ limit: 2, offset, fromMs: baseMs - 10, toMs: baseMs + 1000 });
      const ids = (page: Awaited<ReturnType<typeof flowPage>>) => page.events.map((event) => event.eventId);
      expect(ids(await flowPage(0))).toEqual(["first", "first:session-phase:1"]);
      expect(await flowPage(0)).toMatchObject({ hasMore: true });
      expect(ids(await flowPage(2))).toEqual(["second", "third"]);
      expect(await flowPage(2)).toMatchObject({ hasMore: false });
      expect(ids(await overviewPage(0))).toEqual(["second", "first"]);
      const lastPage = await overviewPage(2);
      expect(ids(lastPage)).toEqual(["first:session-phase:1"]);
      expect(lastPage).toMatchObject({ hasMore: false, summaryTruncated: false, summary: { eventCount: 3, inputTokens: 140 } });
    } finally {
      await f.db.close();
    }
  });

  it("keeps valid explicit experiment arms on their structured-context events only", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", "Bot:Owner");
      f.evidence("run", "wf-1", "baseline", 1, baseMs, {
        arm: "experiment",
        stats: { arm: "experiment" },
        structuredContext: { stats: { arm: "baseline", inputTokens: 100, outputTokens: 100 } },
        session: { phases: [{ phase: "pre-run", arm: "baseline", inputTokens: 10 }] },
      });
      f.observation("run", "wf-1", "baseline", 1, baseMs, { phase: "structured-context", input: 100, output: 100,
        metadata: { source: "structuredContext.stats", arm: "experiment" } });
      f.evidence("run", "wf-1", "experiment", 2, baseMs + 1, {
        structuredContext: { stats: { arm: "experiment", inputTokens: 100, outputTokens: 80 } },
      });
      f.evidence("run", "wf-1", "invalid", 3, baseMs + 2, {
        stats: { arm: "baseline" },
        structuredContext: { stats: { arm: "private-not-an-arm", inputTokens: 50, outputTokens: 50 } },
      });
      f.evidence("run", "wf-1", "arm-only", 4, baseMs + 3, { structuredContext: { stats: { arm: "experiment" } } });
      f.observation("run", "wf-1", null, 5, baseMs + 4, { id: "standalone", input: 30, output: 30,
        metadata: { source: "structuredContext.stats", arm: "experiment" } });

      const detail = await f.repo.listByFlowId("run");
      expect(detail.events.map((event) => [event.eventId, event.compression.arm])).toEqual([
        ["baseline", "baseline"], ["baseline:session-phase:1", undefined], ["experiment", "experiment"],
        ["invalid", undefined], ["compression-observation:standalone", undefined],
      ]);
      expect(detail.events[0]).toMatchObject({ arm: "baseline", inputTokens: 100, outputTokens: 100 });
      expect(JSON.stringify(detail)).not.toContain("private-not-an-arm");
      const overview = await f.repo.listOverview({ limit: 10 });
      expect(overview.events).toHaveLength(5);
      expect(overview.events.every((event) => event.arm === undefined && event.compression.arm === undefined)).toBe(true);
      expect(overview.summary).toMatchObject({ eventCount: 5, inputTokens: 280, outputTokens: 260 });

      f.raw.exec("DROP TABLE workflow_compression_observations");
      const journalOnly = await f.repo.listByFlowId("run");
      expect(journalOnly.events.map((event) => [event.eventId, event.compression.arm])).toEqual([
        ["baseline", "baseline"], ["baseline:session-phase:1", undefined], ["experiment", "experiment"],
        ["invalid", undefined],
      ]);
    } finally {
      await f.db.close();
    }
  });

  it("keeps parity from canonical journal stats in flow detail across projection merge and fallback", async () => {
    const f = sqliteFixture();
    try {
      f.run("run", "wf-1", "Bot:Owner");
      const forged = [{ field: "wrong-source", status: "match", layerDigests: matchDigests }];
      f.evidence("run", "wf-1", "current", 1, baseMs, {
        evidence: forged,
        stats: { evidence: forged },
        structuredContext: { stats: { inputTokens: 100, outputTokens: 60, evidence: [
          { field: "Approval.id:v1-OK", consumer: "review", status: "match", layerDigests: matchDigests },
          { field: "amount", status: "mismatch", layerDigests: { ...matchDigests, finalRequest: digestB } },
          { field: "currency", status: "unavailable", layerDigests: { prompt: digestA } },
        ] } },
        session: { summary: { inputTokens: 20, evidence: forged }, phases: [{ phase: "pre-run", inputTokens: 10, evidence: forged }] },
      });
      f.observation("run", "wf-1", "current", 1, baseMs, { phase: "structured-context", input: 120, output: 65,
        metadata: { source: "structuredContext.stats", evidence: forged, evidenceFields: forged } });
      f.evidence("run", "wf-1", "legacy", 2, baseMs + 1, { stats: { ...simpleLegacy, evidence: forged } });
      f.observation("run", "wf-1", null, 3, baseMs + 2, { id: "standalone", phase: "structured-context", input: 30, output: 30,
        metadata: { source: "structuredContext.stats", evidence: forged, evidenceFields: forged } });
      const expected = [
        { field: "Approval.id:v1-OK", consumer: "review", status: "match", missingLayers: [] },
        { field: "amount", status: "mismatch", missingLayers: [] },
        { field: "currency", status: "unavailable", missingLayers: ["structured", "finalRequest"] },
      ];

      const detail = await f.repo.listByFlowId("run");
      expect(detail.events[0]).toMatchObject({ eventId: "current", inputTokens: 120, evidenceFields: expected });
      expect(detail.events[0].compression.evidenceFields).toEqual(expected);
      expect(detail.events.slice(1).every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
      for (const privateValue of ["wrong-source", "layerDigests", digestA, digestB]) {
        expect(JSON.stringify(detail)).not.toContain(privateValue);
      }
      const overview = await f.repo.listOverview();
      // Legacy root metrics still contribute both source rows but only one aggregate.
      expect(overview.events).toHaveLength(6);
      expect(overview.events.every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
      expect(overview.summary).toMatchObject({ eventCount: 6, inputTokens: 190, outputTokens: 120, savedTokens: 70 });
      expect(JSON.stringify(overview)).not.toContain("evidenceFields");

      f.raw.exec("DROP TABLE workflow_compression_observations");
      const journalOnly = await f.repo.listByFlowId("run");
      expect(journalOnly.events[0]).toMatchObject({ inputTokens: 100, evidenceFields: expected });
      expect(journalOnly.events[0].compression.evidenceFields).toEqual(expected);
      expect(journalOnly.events.slice(1).every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
    } finally {
      await f.db.close();
    }
  });

  it("does not turn unexpected projection SQL failures into evidence-only responses", async () => {
    const f = sqliteFixture();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      f.raw.exec("ALTER TABLE workflow_compression_observations RENAME COLUMN metadata_json TO incompatible_metadata");
      await expect(f.repo.listByFlowId("run")).rejects.toThrow(/metadata_json/);
    } finally {
      warn.mockRestore();
      await f.db.close();
    }
  });
});
