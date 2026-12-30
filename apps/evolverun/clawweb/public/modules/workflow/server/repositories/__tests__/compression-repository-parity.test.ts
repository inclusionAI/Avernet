import { once } from "node:events";
import express from "express";
import { describe, expect, it, vi } from "vitest";
import { projectCompressionObservations } from "@avernet/clawevolve/server/repositories/context-compression-observation-projector";
import { createCompressionRouter } from "../../routes/compression.js";
import { MAX_COMPRESSION_AGGREGATE_ROWS, type CompressionListResult, type CompressionOverview, type CompressionRepository } from "../compression-repository.js";
import { baseMs, digestA, digestB, matchDigests, simpleLegacy, sqliteFixture } from "./compression-repository-fixture.js";

const journalEvidence = [{ field: "Approval.id", consumer: "review", status: "unavailable", layerDigests: { prompt: digestA } }];
const sanitizedJournalEvidence = [{ field: "Approval.id", consumer: "review", status: "unavailable", missingLayers: ["structured", "finalRequest"] }];

async function recordCompression(f: ReturnType<typeof sqliteFixture>, compression: unknown, project: boolean) {
  f.run("run", "wf-1", "Bot:Owner");
  f.evidence("run", "wf-1", "current", 1, baseMs, compression);
  if (project) {
    await projectCompressionObservations(f.db, {
      eventId: "current", eventSeq: 1, flowId: "run", workflowId: "wf-1", nodeId: "agent",
      eventType: "node.completed", producer: "controller", occurredAtMs: baseMs, payloadDigest: digestB,
      payload: { evidence: { compression } },
    });
  }
}

async function readCompressionRoutes(repository: CompressionRepository) {
  const app = express();
  app.use((req, _res, next) => { req.isAdmin = true; next(); });
  app.use("/api", createCompressionRouter(repository));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("test server did not bind");
    const get = async (path: string) => {
      const response = await fetch(`http://127.0.0.1:${address.port}/api${path}`);
      expect(response.status).toBe(200);
      return response.text();
    };
    return await Promise.all([get("/runs/run/compression"), get("/compression/overview")]);
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

describe("CompressionRepository parity boundaries", () => {
  const coverageCases = ["projected", "empty projection table", "missing projection table"].flatMap((mode) =>
    ["experiment", undefined].map((arm) => ({ mode, arm })),
  );
  it.each(coverageCases)("counts a parity-only run as observed without token metrics ($mode, $arm)", async ({ mode, arm }) => {
    const f = sqliteFixture();
    try {
      if (mode === "missing projection table") f.raw.exec("DROP TABLE workflow_compression_observations");
      const project = mode === "projected";
      await recordCompression(f, { structuredContext: { stats: { arm, evidence: journalEvidence } } }, project);
      f.run("no-evidence", "wf-1", "Bot:Owner");
      // A forged result without matching digests is not an observation.
      f.evidence("no-evidence", "wf-1", "invalid", 1, baseMs, {
        structuredContext: { stats: { arm: "experiment", evidence: [{ field: "invalid", status: "match" }] } },
      });
      const [detailJson, overviewJson] = await readCompressionRoutes(f.repo);
      const detail = JSON.parse(detailJson) as CompressionListResult;
      const overview = JSON.parse(overviewJson) as CompressionOverview;
      const absentMetrics = { inputTokens: null, outputTokens: null, savedTokens: null };
      expect(detail.events).toMatchObject([{
        event_type: project ? "compression.observation" : "node.completed",
        compression: { primary: false, evidenceFields: sanitizedJournalEvidence },
      }]);
      expect(overview.events).toEqual([]);
      expect(overviewJson).not.toMatch(/evidenceFields|Approval\.id|layerDigests/);
      expect(overview.summary).toMatchObject({
        observedFlowCount: 1, flowCount: 1, totalRunCount: 2, unobservedRunCount: 1,
        metricEventCount: 0, sourceEventCount: 0, ...absentMetrics, tokensSaved: null,
      });
      expect(overview.summary.instances).toEqual(expect.arrayContaining([
        expect.objectContaining({ flowId: "run", observed: true, eventCount: 1, lastTimestamp: baseMs, ...absentMetrics }),
        expect.objectContaining({ flowId: "no-evidence", observed: false, eventCount: 0, ...absentMetrics }),
      ]));
      if (arm) expect(overview.summary.armSummaries).toMatchObject([{ arm, eventCount: 1, ...absentMetrics }]);
      else expect(overview.summary.armSummaries).toEqual([]);
    } finally {
      await f.db.close();
    }
  });

  it("does not let evidence-only observations invalidate measured run or overview totals", async () => {
    const f = sqliteFixture();
    try {
      await recordCompression(f, { structuredContext: { stats: { evidence: journalEvidence } } }, true);
      f.evidence("run", "wf-1", "measured", 2, baseMs + 1, simpleLegacy);
      f.run("evidence-only", "wf-1", "Bot:Owner");
      f.evidence("evidence-only", "wf-1", "later-evidence", 1, baseMs + 2, {
        structuredContext: { stats: { evidence: journalEvidence } },
      });
      const [, overviewJson] = await readCompressionRoutes(f.repo);
      const overview = JSON.parse(overviewJson) as CompressionOverview;
      const measured = { inputTokens: 40, outputTokens: 25, savedTokens: 15 };
      expect(overview.summary).toMatchObject({
        observedFlowCount: 2, unobservedRunCount: 0, metricEventCount: 1, ...measured,
      });
      expect(overview.summary.instances).toMatchObject([
        { flowId: "evidence-only", observed: true, eventCount: 1, inputTokens: null, outputTokens: null, savedTokens: null },
        { flowId: "run", observed: true, eventCount: 2, ...measured },
      ]);
    } finally {
      await f.db.close();
    }
  });

  it("keeps coverage counts aligned with the scoped instance table across time boundaries", async () => {
    const f = sqliteFixture();
    try {
      await recordCompression(f, { structuredContext: { stats: { evidence: journalEvidence } } }, false);
      f.raw.prepare("UPDATE flow_runs SET started_at = ? WHERE flow_id = ?").run(baseMs / 1000 - 86_400, "run");
      f.run("in-window", "wf-1", "Bot:Owner");
      f.run("other-owner", "wf-1", "Bot:Other");
      f.evidence("other-owner", "wf-1", "other", 1, baseMs, {
        structuredContext: { stats: { evidence: journalEvidence } },
      });

      const { summary } = await f.repo.listOverview({
        fromMs: baseMs, workflowId: "wf-1", allowedBotOrigins: ["Bot:Owner"],
      });
      expect(summary).toMatchObject({
        flowCount: 1, observedFlowCount: 1, totalRunCount: 2, unobservedRunCount: 1,
        metricEventCount: 0, inputTokens: null, outputTokens: null, savedTokens: null,
      });
      expect(summary.instances.map(({ flowId, observed }) => ({ flowId, observed }))).toEqual([
        { flowId: "in-window", observed: false }, { flowId: "run", observed: true },
      ]);
    } finally {
      await f.db.close();
    }
  });

  it.each(["projected", "empty projection table", "missing projection table"])(
    "keeps canonical arm-only parity separate from legacy metrics (%s)", async (mode) => {
      const f = sqliteFixture();
      try {
        if (mode === "missing projection table") f.raw.exec("DROP TABLE workflow_compression_observations");
        const forged = [{ field: "legacy-only", status: "match", layerDigests: matchDigests }];
        await recordCompression(f, {
          evidence: forged,
          stats: { inputTokens: 100, outputTokens: 60, evidence: forged },
          structuredContext: { stats: { arm: "experiment", evidence: journalEvidence } },
        }, mode === "projected");

        const [detailJson, overviewJson] = await readCompressionRoutes(f.repo);
        const detail = JSON.parse(detailJson) as CompressionListResult;
        const overview = JSON.parse(overviewJson) as CompressionOverview;
        expect(detailJson).not.toMatch(new RegExp(`legacy-only|layerDigests|${digestA}|${digestB}`));
        expect(overviewJson).not.toMatch(new RegExp(`evidenceFields|Approval\\.id|legacy-only|layerDigests|${digestA}|${digestB}`));

        const structured = detail.events.filter((event) => event.compression.source === "structuredContext.stats");
        expect.soft(structured).toMatchObject([{
          event_type: mode === "projected" ? "compression.observation" : "node.completed",
          compression: { arm: "experiment" },
        }]);
        const withEvidence = detail.events.flatMap(({ compression }) => compression.evidenceFields === undefined
          ? [] : [{ source: compression.source, evidenceFields: compression.evidenceFields }]);
        expect.soft(withEvidence).toEqual([{ source: "structuredContext.stats", evidenceFields: sanitizedJournalEvidence }]);
        expect(overview.summary).toMatchObject({
          inputTokens: 100, outputTokens: 60, savedTokens: 40, metricEventCount: 1,
          armSummaries: [{
            arm: "experiment", eventCount: 1, inputTokens: null, outputTokens: null,
            savedTokens: null, rawSavedTokens: null, netSavedTokens: null, averageRatio: null, averageDurationMs: null,
          }],
        });
      } finally {
        await f.db.close();
      }
    },
  );

  it.each([false, true])("preserves the reported fallback beside parity (projected: %s)", async (project) => {
    const f = sqliteFixture();
    try {
      await recordCompression(f, {
        structuredContext: { stats: { arm: "experiment", status: "fallback", evidence: journalEvidence } },
      }, project);
      const [detailJson, overviewJson] = await readCompressionRoutes(f.repo);
      expect((JSON.parse(detailJson) as CompressionListResult).events).toMatchObject([{
        compression: { source: "structuredContext.stats", primary: true, status: "fallback", evidenceFields: sanitizedJournalEvidence },
      }]);
      expect((JSON.parse(overviewJson) as CompressionOverview).summary).toMatchObject({
        metricEventCount: 1, fallbackCount: 1, inputTokens: null,
        armSummaries: [{ arm: "experiment", eventCount: 1, fallbackCount: 1, inputTokens: null }],
      });
    } finally {
      await f.db.close();
    }
  });

  it.each([
    { project: false, carrier: "session.summary" }, { project: true, carrier: "session.summary" },
    { project: false, carrier: "event" }, { project: true, carrier: "event" },
  ])("counts fallback without replacing $carrier measurements (projected: $project)", async ({ project, carrier }) => {
    const f = sqliteFixture();
    try {
      const counts = { inputTokens: 80, outputTokens: 50 };
      await recordCompression(f, {
        ...(carrier === "event" ? counts : { session: { summary: { phaseCount: 1, ...counts } } }),
        structuredContext: { stats: { arm: "experiment", status: "fallback", evidence: journalEvidence } },
      }, project);
      const [detailJson, overviewJson] = await readCompressionRoutes(f.repo);
      const detail = JSON.parse(detailJson) as CompressionListResult;
      expect.soft(detail.events.filter((event) => event.compression.primary)).toMatchObject([{
        compression: { source: carrier, ...counts },
      }]);
      const structured = detail.events.find((event) => event.compression.source === "structuredContext.stats");
      expect.soft(structured?.compression).toMatchObject({ primary: false, status: "fallback", evidenceFields: sanitizedJournalEvidence });
      expect.soft(structured?.compression).not.toHaveProperty("inputTokens");
      expect((JSON.parse(overviewJson) as CompressionOverview).summary).toMatchObject({
        ...counts, savedTokens: 30, fallbackCount: 1, metricEventCount: 1,
        instances: [{ ...counts, savedTokens: 30, fallbackCount: 1 }],
        armSummaries: [{ arm: "experiment", fallbackCount: 1, inputTokens: null, outputTokens: null }],
      });
    } finally {
      await f.db.close();
    }
  });

  it.each([false, true])("does not spend the overview budget on parity-only rows (projected: %s)", async (project) => {
    const f = sqliteFixture();
    try {
      if (!project) f.raw.exec("DROP TABLE workflow_compression_observations");
      // Two normalized sources per envelope would exceed the cap if both used a metric slot.
      const eventCount = Math.floor(MAX_COMPRESSION_AGGREGATE_ROWS / 2) + 1;
      const compression = {
        inputTokens: 100, outputTokens: 60,
        structuredContext: { stats: { arm: "experiment", evidence: journalEvidence } },
      };
      await recordCompression(f, compression, project);
      f.raw.transaction(() => {
        for (let seq = 2; seq <= eventCount; seq++) {
          f.evidence("run", "wf-1", `event-${seq}`, seq, baseMs + seq, compression);
        }
      })();
      if (project) {
        // Duplicate the real projected row shape for the rest of the journal;
        // these projection token counts are inherited from the outer object.
        f.raw.exec(`INSERT INTO workflow_compression_observations (
          observation_id, event_id, event_seq, flow_id, workflow_id, node_id,
          phase, algorithm_id, schema_version, status, input_tokens, output_tokens, metadata_json, occurred_at_ms
        ) SELECT e.event_id, e.event_id, e.event_seq, e.flow_id, e.workflow_id, e.node_id,
          o.phase, o.algorithm_id, o.schema_version, o.status, o.input_tokens, o.output_tokens, o.metadata_json, e.occurred_at_ms
        FROM workflow_run_evidence_events e CROSS JOIN workflow_compression_observations o
        WHERE o.event_id = 'current' AND e.event_id <> 'current'`);
      }

      const detail = await f.repo.listByFlowId("run", { limit: 2 });
      const parity = detail.events.find((event) => event.compression.source === "structuredContext.stats");
      expect.soft(parity?.compression).toMatchObject({ primary: false, evidenceFields: sanitizedJournalEvidence });
      expect.soft(parity?.compression).not.toHaveProperty("inputTokens");
      expect.soft(parity?.compression).not.toHaveProperty("outputTokens");
      const overview = await f.repo.listOverview({ limit: 3 });
      expect.soft(overview.events.map((event) => event.eventId)).toEqual([
        `event-${eventCount}`, `event-${eventCount - 1}`, `event-${eventCount - 2}`,
      ]);
      expect.soft(overview.summaryTruncated).toBe(false);
      expect(overview.summary).toMatchObject({
        eventCount, sourceEventCount: eventCount, metricEventCount: eventCount,
        inputTokens: 100 * eventCount, outputTokens: 60 * eventCount, savedTokens: 40 * eventCount,
        armSummaries: [{
          arm: "experiment", eventCount, flowCount: 1, inputTokens: null, outputTokens: null,
          savedTokens: null, rawSavedTokens: null, netSavedTokens: null, averageRatio: null, averageDurationMs: null,
        }],
      });
    } finally {
      await f.db.close();
    }
  });

  it.each([false, true])("keeps the session summary primary beside detail-only parity (projected: %s)", async (project) => {
    const f = sqliteFixture();
    try {
      const steps = [{ stepId: "step-1", technique: "dedup" }];
      await recordCompression(f, {
        structuredContext: { stats: { steps, evidence: journalEvidence } },
        session: { summary: { phaseCount: 1, inputTokens: 80, outputTokens: 50 } },
      }, project);

      const eventType = project ? "compression.observation" : "node.completed";
      const sessionSummary = {
        eventId: "current", event_type: eventType,
        compression: { source: "session.summary", primary: true, inputTokens: 80, outputTokens: 50 },
      };
      const { events } = await f.repo.listByFlowId("run");
      const entries = events.filter((event) => event.compression.source === "structuredContext.stats");
      expect.soft(entries.map(({ event_type, compression }) => ({
        event_type, primary: compression.primary, steps: compression.steps, evidenceFields: compression.evidenceFields,
      }))).toEqual([{ event_type: eventType, primary: false, steps, evidenceFields: sanitizedJournalEvidence }]);
      expect.soft(events.filter((event) => event.compression.primary)).toMatchObject([sessionSummary]);

      const overview = await f.repo.listOverview();
      expect.soft(overview.events).toMatchObject([sessionSummary]);
      expect(overview.summary).toMatchObject({
        eventCount: 1, sourceEventCount: 1, metricEventCount: 1,
        inputTokens: 80, outputTokens: 50, savedTokens: 30,
      });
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
      expect(overview.events).toHaveLength(6);
      expect(overview.events.every((event) => !event.evidenceFields && !event.compression.evidenceFields)).toBe(true);
      expect(overview.summary).toMatchObject({
        eventCount: 6, inputTokens: 190, outputTokens: 120, savedTokens: 70,
        evidenceIntegrity: { total: 3, match: 1, mismatch: 1, unavailable: 1 },
      });
      const overviewJson = JSON.stringify(overview);
      for (const privateValue of ["evidenceFields", "Approval.id:v1-OK", "wrong-source", "layerDigests", digestA, digestB]) {
        expect(overviewJson).not.toContain(privateValue);
      }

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
